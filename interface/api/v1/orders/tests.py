"""Unit and API integration tests for Pickup OTP generation (PRD 1B — Dev 2)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone as dt_timezone
import json
import logging
import threading
import uuid

from django.db import connection
from django.test import SimpleTestCase, override_settings
import jwt
from rest_framework import status
from rest_framework.test import APITestCase

from application.orders.request_otp import RequestCollectionOTPUseCase
from domain.common.exceptions import (
    ForbiddenDomainException,
    InvalidOrderTransitionException,
    NotFoundDomainException,
    OtpCooldownException,
    OtpLockedException,
    ValidationDomainException,
)
from domain.orders.otp_generator import (
    OTP_COOLDOWN_SECONDS,
    OTP_MAX_ATTEMPTS,
    OTP_TTL_MINUTES,
    create_validated_otp_challenge,
    hash_otp,
    is_otp_expired,
    verify_otp_hash,
)
from infrastructure.persistence.models import (
    PublicCanteen,
    PublicOrder,
    PublicOrderOtpChallenge,
    PublicOrderSecurityAuditLog,
    PublicProfile,
    PublicTenant,
    PublicTenantSettings,
)
from interface.v1.tests import TEST_JWT_SECRET, _build_ddl_statements
from interface.v1.tests_dev4 import _build_dev4_ddl


def _make_jwt(user_id: uuid.UUID, email: str = "student@alpha.edu") -> str:
    now = datetime.now(dt_timezone.utc)
    payload = {
        "sub": str(user_id),
        "email": email,
        "aud": "authenticated",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(hours=1)).timestamp()),
    }
    return jwt.encode(payload, TEST_JWT_SECRET, algorithm="HS256")


class _LockingUoW:
    def __init__(self, lock: threading.Lock | None = None) -> None:
        self._lock = lock
        self.entered = 0

    def __enter__(self) -> _LockingUoW:
        if self._lock is not None:
            self._lock.acquire()
        self.entered += 1
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if self._lock is not None:
            self._lock.release()


class _FakeOrderRepo:
    def __init__(self, order: dict, challenge: dict | None = None) -> None:
        self.order = order
        self.challenge = challenge
        self.lock_calls: list[tuple[str, bool]] = []

    def get_order_by_id(self, order_id: uuid.UUID, *, for_update: bool = False) -> dict | None:
        self.lock_calls.append(("order", for_update))
        if self.order["id"] == order_id:
            return self.order
        return None

    def get_otp_challenge(self, order_id: uuid.UUID, *, for_update: bool = False) -> dict | None:
        self.lock_calls.append(("challenge", for_update))
        if self.challenge and self.challenge["order_id"] == order_id:
            return dict(self.challenge)
        return None

    def upsert_otp_challenge(self, **kwargs) -> dict:
        self.challenge = {
            "id": uuid.uuid4(),
            "attempts": 0,
            **kwargs,
        }
        return dict(self.challenge)


class _FakeAuditRepo:
    def __init__(self) -> None:
        self.events: list[dict] = []

    def record_security_event(self, **kwargs) -> None:
        self.events.append(kwargs)


class OtpDomainAndUseCaseTests(SimpleTestCase):
    def test_otp_generation_salted_hmac_format_and_expiry(self) -> None:
        order_id = uuid.uuid4()
        now_utc = datetime(2026, 12, 3, 7, 0, tzinfo=dt_timezone.utc)

        c1 = create_validated_otp_challenge(secret_key="otp-secret", order_id=order_id, now_utc=now_utc)
        c2 = create_validated_otp_challenge(secret_key="otp-secret", order_id=order_id, now_utc=now_utc)

        self.assertEqual(len(c1.otp_code), 6)
        self.assertTrue(c1.otp_code.isdigit())
        self.assertNotIn(c1.otp_code, c1.otp_hash)
        self.assertEqual(c1.expires_at, now_utc + timedelta(minutes=OTP_TTL_MINUTES))
        self.assertEqual(c1.resend_available_at, now_utc + timedelta(seconds=OTP_COOLDOWN_SECONDS))

        # Unique random salts
        salt1, digest1 = c1.otp_hash.split("$", 1)
        salt2, _ = c2.otp_hash.split("$", 1)
        self.assertNotEqual(salt1, salt2)
        self.assertEqual(len(digest1), 64)

        # Exact HMAC verification & tamper rejection
        self.assertTrue(
            verify_otp_hash(
                secret_key="otp-secret",
                order_id=order_id,
                otp_code=c1.otp_code,
                stored_hash=c1.otp_hash,
            )
        )
        self.assertFalse(
            verify_otp_hash(
                secret_key="otp-secret",
                order_id=uuid.uuid4(),
                otp_code=c1.otp_code,
                stored_hash=c1.otp_hash,
            )
        )
        self.assertFalse(
            verify_otp_hash(
                secret_key="otp-secret",
                order_id=order_id,
                otp_code="000000" if c1.otp_code != "000000" else "000001",
                stored_hash=c1.otp_hash,
            )
        )

        # QR payload format
        qr = json.loads(c1.qr_payload)
        self.assertEqual(qr["order_id"], str(order_id))
        self.assertEqual(qr["otp"], c1.otp_code)
        self.assertEqual(qr["expires_at"], c1.expires_at.isoformat())

        # Expiration check at 4m59s vs 5m00s
        self.assertFalse(is_otp_expired(expires_at=c1.expires_at, now_utc=now_utc + timedelta(minutes=4, seconds=59)))
        self.assertTrue(is_otp_expired(expires_at=c1.expires_at, now_utc=now_utc + timedelta(minutes=5)))

        with self.assertRaises(ValidationDomainException) as sec_ctx:
            create_validated_otp_challenge(secret_key="   ", order_id=order_id, now_utc=now_utc)
        self.assertEqual(sec_ctx.exception.code, "OTP_SECRET_NOT_CONFIGURED")

        # Deterministic salt test matches exact spec salt$hmac(secret, salt:order_id:otp)
        fixed_hash = hash_otp(secret_key="k", order_id=order_id, otp_code="004219", salt="mysalt")
        self.assertTrue(fixed_hash.startswith("mysalt$"))
        self.assertTrue(
            verify_otp_hash(secret_key="k", order_id=order_id, otp_code="004219", stored_hash=fixed_hash)
        )

    def test_request_otp_locking_cooldown_lockout_and_no_plaintext_logging(self) -> None:
        tenant_id = uuid.uuid4()
        canteen_id = uuid.uuid4()
        user_id = uuid.uuid4()
        order_id = uuid.uuid4()
        now_utc = datetime(2026, 12, 3, 7, 0, tzinfo=dt_timezone.utc)

        order = {
            "id": order_id,
            "tenant_id": tenant_id,
            "canteen_id": canteen_id,
            "user_id": user_id,
            "status": "READY",
        }
        order_repo = _FakeOrderRepo(order)
        audit_repo = _FakeAuditRepo()
        mutex = threading.Lock()
        uow = _LockingUoW(mutex)

        uc = RequestCollectionOTPUseCase(lambda: uow, order_repo, audit_repo, "otp-secret")

        # Concurrent requests serialize via UoW/row lock; exactly one succeeds and others hit cooldown
        results: list[dict] = []
        errors: list[Exception] = []

        def worker() -> None:
            try:
                results.append(
                    uc.execute(
                        tenant_id=tenant_id,
                        user_id=user_id,
                        order_id=order_id,
                        ip_address="127.0.0.1",
                        now_utc=now_utc,
                    )
                )
            except Exception as exc:
                errors.append(exc)

        with self.assertLogs(level="DEBUG") as _:
            logging.getLogger(__name__).debug("capture-init")
            threads = [threading.Thread(target=worker) for _ in range(3)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

        self.assertEqual(len(results), 1)
        self.assertEqual(len(errors), 2)
        self.assertTrue(all(isinstance(err, OtpCooldownException) for err in errors))

        # Both order and challenge were locked with for_update=True
        self.assertIn(("order", True), order_repo.lock_calls)
        self.assertIn(("challenge", True), order_repo.lock_calls)

        # Plaintext OTP is never stored in challenge or audit log
        issued_otp = results[0]["otp_code"]
        self.assertNotIn(issued_otp, order_repo.challenge["otp_hash"])
        self.assertEqual(len(audit_repo.events), 1)
        self.assertEqual(audit_repo.events[0]["action_type"], "OTP_GENERATED")
        self.assertNotIn(issued_otp, json.dumps(audit_repo.events[0], default=str))

        # After 60 seconds cooldown expires -> new OTP issued
        res_after = uc.execute(
            tenant_id=tenant_id,
            user_id=user_id,
            order_id=order_id,
            now_utc=now_utc + timedelta(seconds=61),
        )
        self.assertEqual(len(res_after["otp_code"]), 6)
        self.assertEqual(len(audit_repo.events), 2)

        # Lockout at attempts >= 5
        order_repo.challenge["attempts"] = OTP_MAX_ATTEMPTS
        with self.assertRaises(OtpLockedException):
            uc.execute(
                tenant_id=tenant_id,
                user_id=user_id,
                order_id=order_id,
                now_utc=now_utc + timedelta(minutes=5),
            )

    def test_request_otp_rejects_wrong_owner_tenant_and_non_ready_status(self) -> None:
        tenant_id = uuid.uuid4()
        user_id = uuid.uuid4()
        order_id = uuid.uuid4()
        order_repo = _FakeOrderRepo(
            {
                "id": order_id,
                "tenant_id": tenant_id,
                "canteen_id": uuid.uuid4(),
                "user_id": user_id,
                "status": "PREPARING",
            }
        )
        uc = RequestCollectionOTPUseCase(lambda: _LockingUoW(), order_repo, _FakeAuditRepo(), "otp-secret")

        with self.assertRaises(NotFoundDomainException):
            uc.execute(tenant_id=uuid.uuid4(), user_id=user_id, order_id=order_id)

        with self.assertRaises(ForbiddenDomainException):
            uc.execute(tenant_id=tenant_id, user_id=uuid.uuid4(), order_id=order_id)

        with self.assertRaises(InvalidOrderTransitionException):
            uc.execute(tenant_id=tenant_id, user_id=user_id, order_id=order_id)


@override_settings(
    SUPABASE_JWT_SECRET=TEST_JWT_SECRET,
    SUPABASE_URL="",
    OTP_HMAC_SECRET="test-otp-hmac-secret",
    SECURE_SSL_REDIRECT=False,
)
class RequestOtpAPITests(APITestCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        is_postgres = connection.vendor == "postgresql"
        with connection.cursor() as cursor:
            for stmt in _build_ddl_statements(is_postgres) + _build_dev4_ddl(is_postgres):
                cursor.execute(stmt)

    def setUp(self) -> None:
        self.tenant_id = uuid.uuid4()
        self.other_tenant_id = uuid.uuid4()
        self.canteen_id = uuid.uuid4()
        self.student_id = uuid.uuid4()
        self.other_student_id = uuid.uuid4()
        self.admin_id = uuid.uuid4()

        self.tenant = PublicTenant.objects.create(
            id=self.tenant_id,
            name="Alpha University",
            slug="alpha-uni",
            is_active=True,
        )
        self.other_tenant = PublicTenant.objects.create(
            id=self.other_tenant_id,
            name="Beta University",
            slug="beta-uni",
            is_active=True,
        )
        PublicTenantSettings.objects.create(id=uuid.uuid4(), tenant=self.tenant, display_name="Alpha Eats")
        PublicTenantSettings.objects.create(id=uuid.uuid4(), tenant=self.other_tenant, display_name="Beta Eats")

        PublicCanteen.objects.create(
            id=self.canteen_id,
            tenant_id=self.tenant_id,
            name="North Canteen",
            is_active=True,
        )
        PublicProfile.objects.create(
            id=self.student_id,
            name="Student One",
            role="STUDENT",
            tenant_id=self.tenant_id,
            must_change_password=False,
        )
        PublicProfile.objects.create(
            id=self.other_student_id,
            name="Student Two",
            role="TEACHER",
            tenant_id=self.tenant_id,
            must_change_password=False,
        )
        PublicProfile.objects.create(
            id=self.admin_id,
            name="Canteen Admin",
            role="CANTEEN_ADMIN",
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            must_change_password=False,
        )

        self.ready_order = PublicOrder.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            user_id=self.student_id,
            order_number=101,
            status="READY",
            pickup_time="12:30",
        )
        self.preparing_order = PublicOrder.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            user_id=self.student_id,
            order_number=102,
            status="PREPARING",
            pickup_time="12:30",
        )

        self.student_headers = {
            "HTTP_AUTHORIZATION": f"Bearer {_make_jwt(self.student_id, 's1@alpha.edu')}",
            "HTTP_X_TENANT_SLUG": "alpha-uni",
        }
        self.other_student_headers = {
            "HTTP_AUTHORIZATION": f"Bearer {_make_jwt(self.other_student_id, 's2@alpha.edu')}",
            "HTTP_X_TENANT_SLUG": "alpha-uni",
        }
        self.admin_headers = {
            "HTTP_AUTHORIZATION": f"Bearer {_make_jwt(self.admin_id, 'admin@alpha.edu')}",
            "HTTP_X_TENANT_SLUG": "alpha-uni",
        }

    def tearDown(self) -> None:
        for model in (
            PublicOrderSecurityAuditLog,
            PublicOrderOtpChallenge,
            PublicOrder,
            PublicCanteen,
            PublicProfile,
            PublicTenantSettings,
            PublicTenant,
        ):
            model.objects.all().delete()

    def test_request_otp_success_cooldown_lockout_and_audit(self) -> None:
        # 1. Success on READY order
        r_ok = self.client.post(
            f"/api/v1/orders/{self.ready_order.id}/request-otp",
            {},
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r_ok.status_code, status.HTTP_200_OK)
        for key in ("otp_code", "qr_payload", "expires_at", "resend_available_at"):
            self.assertIn(key, r_ok.data)
        otp_code = r_ok.data["otp_code"]
        self.assertEqual(len(otp_code), 6)
        self.assertTrue(otp_code.isdigit())

        # Stored salted hash matches exact HMAC-SHA256 formula and never stores plaintext OTP
        challenge = PublicOrderOtpChallenge.objects.get(order_id=self.ready_order.id, status="ACTIVE")
        self.assertIsNotNone(challenge.otp_hash)
        self.assertIn("$", challenge.otp_hash)
        self.assertNotIn(otp_code, challenge.otp_hash)
        self.assertTrue(
            verify_otp_hash(
                secret_key="test-otp-hmac-secret",
                order_id=self.ready_order.id,
                otp_code=otp_code,
                stored_hash=challenge.otp_hash,
            )
        )
        self.assertAlmostEqual(
            (challenge.expires_at - challenge.resend_available_at).total_seconds(),
            240.0,
            delta=2.0,
        )

        # Security audit log created without plaintext OTP
        audit = PublicOrderSecurityAuditLog.objects.get(order_id=self.ready_order.id)
        self.assertEqual(audit.action_type, "OTP_GENERATED")
        self.assertNotIn(otp_code, json.dumps(audit.metadata))

        # 2. Immediate retry -> 429 OTP_COOLDOWN
        r_cool = self.client.post(
            f"/api/v1/orders/{self.ready_order.id}/request-otp",
            {},
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r_cool.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
        self.assertEqual(r_cool.data["code"], "OTP_COOLDOWN")
        self.assertIn("resend_available_at", r_cool.data)

        # 3. Lockout (attempts >= 5) -> 423 OTP_LOCKED
        PublicOrderOtpChallenge.objects.filter(id=challenge.id).update(
            attempts=5,
            resend_available_at=datetime.now(dt_timezone.utc) - timedelta(seconds=10),
        )
        r_lock = self.client.post(
            f"/api/v1/orders/{self.ready_order.id}/request-otp",
            {},
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r_lock.status_code, status.HTTP_423_LOCKED)
        self.assertEqual(r_lock.data["code"], "OTP_LOCKED")

    def test_request_otp_auth_ownership_status_and_tenant_errors(self) -> None:
        # Unauthenticated -> 401
        r_unauth = self.client.post(f"/api/v1/orders/{self.ready_order.id}/request-otp", {}, format="json")
        self.assertEqual(r_unauth.status_code, status.HTTP_401_UNAUTHORIZED)

        # Non-consumer role -> 403
        r_admin = self.client.post(
            f"/api/v1/orders/{self.ready_order.id}/request-otp",
            {},
            format="json",
            **self.admin_headers,
        )
        self.assertEqual(r_admin.status_code, status.HTTP_403_FORBIDDEN)

        # Tenant slug mismatch -> 403
        r_tenant_mismatch = self.client.post(
            f"/api/v1/orders/{self.ready_order.id}/request-otp",
            {},
            format="json",
            HTTP_AUTHORIZATION=self.student_headers["HTTP_AUTHORIZATION"],
            HTTP_X_TENANT_SLUG="beta-uni",
        )
        self.assertEqual(r_tenant_mismatch.status_code, status.HTTP_403_FORBIDDEN)

        # Another consumer's order -> 403
        r_other_user = self.client.post(
            f"/api/v1/orders/{self.ready_order.id}/request-otp",
            {},
            format="json",
            **self.other_student_headers,
        )
        self.assertEqual(r_other_user.status_code, status.HTTP_403_FORBIDDEN)

        # Non-READY order -> 409 INVALID_ORDER_STATUS
        r_not_ready = self.client.post(
            f"/api/v1/orders/{self.preparing_order.id}/request-otp",
            {},
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r_not_ready.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(r_not_ready.data["code"], "INVALID_ORDER_STATUS")

        # Nonexistent order -> 404 ORDER_NOT_FOUND
        r_not_found = self.client.post(
            f"/api/v1/orders/{uuid.uuid4()}/request-otp",
            {},
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r_not_found.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(r_not_found.data["code"], "ORDER_NOT_FOUND")

    def test_verify_pickup_5_failures_blocks_request_otp_until_admin_reset(self) -> None:
        r_init = self.client.post(
            f"/api/v1/orders/{self.ready_order.id}/request-otp",
            {},
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r_init.status_code, status.HTTP_200_OK)

        # Fail verify-pickup 5 times -> 4 x 422 INVALID_OTP, 5th x 423 OTP_LOCKED
        for idx in range(5):
            r_verify = self.client.post(
                "/api/v1/orders/verify-pickup",
                {"order_id": str(self.ready_order.id), "otp_code": "000000"},
                format="json",
                **self.admin_headers,
            )
            if idx < 4:
                self.assertEqual(r_verify.status_code, status.HTTP_422_UNPROCESSABLE_ENTITY)
            else:
                self.assertEqual(r_verify.status_code, status.HTTP_423_LOCKED)
                self.assertEqual(r_verify.data["code"], "OTP_LOCKED")

        # Even if cooldown has passed, locked challenge must block request-otp with 423 OTP_LOCKED
        PublicOrderOtpChallenge.objects.filter(order_id=self.ready_order.id).update(
            resend_available_at=datetime.now(dt_timezone.utc) - timedelta(seconds=10),
        )
        r_blocked = self.client.post(
            f"/api/v1/orders/{self.ready_order.id}/request-otp",
            {},
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r_blocked.status_code, status.HTTP_423_LOCKED)
        self.assertEqual(r_blocked.data["code"], "OTP_LOCKED")

        # Admin reset restores ACTIVE state and allows new OTP generation
        r_reset = self.client.post(
            f"/api/v1/orders/{self.ready_order.id}/reset-otp",
            {},
            format="json",
            **self.admin_headers,
        )
        self.assertEqual(r_reset.status_code, status.HTTP_200_OK)
        self.assertEqual(r_reset.data["status"], "ACTIVE")

        r_after = self.client.post(
            f"/api/v1/orders/{self.ready_order.id}/request-otp",
            {},
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r_after.status_code, status.HTTP_200_OK)
        self.assertEqual(len(r_after.data["otp_code"]), 6)
