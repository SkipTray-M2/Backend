"""Comprehensive unit and API tests for PRD 1A/5A Guest ID provisioning and expiry enforcement."""

from __future__ import annotations

import ast
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
import logging
import pathlib
from unittest.mock import patch
import uuid

from django.core.cache import cache
from django.db import connection
from django.test import SimpleTestCase, override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from domain.accounts.policies import (
    ensure_guest_not_expired,
    generate_temporary_password,
    parse_and_validate_guest_expiry,
    validate_password_strength,
)
from domain.common.exceptions import (
    EmailExistsException,
    GuestExpiredException,
    UnauthorizedDomainException,
    ValidationDomainException,
)
from infrastructure.persistence.models import (
    PublicAdminProvisioningAuditLog,
    PublicCanteen,
    PublicProfile,
    PublicTenant,
    PublicTenantSettings,
)
from interface.v1.container import build_use_cases as real_build_use_cases
from interface.v1.tests import _build_ddl_statements, _make_supabase_jwt

TEST_JWT_SECRET = "test-only-hs256-secret-32-bytes-minimum!"


class _FakeAuthAndSessionGateway:
    """In-memory Auth + Session gateway simulating hashed Supabase Auth passwords."""

    def __init__(self) -> None:
        self.users_by_id: dict[uuid.UUID, dict] = {}
        self.ids_by_email: dict[str, uuid.UUID] = {}
        self.deleted_user_ids: list[uuid.UUID] = []
        self.revoked_user_ids: list[uuid.UUID] = []
        self.valid_refresh_tokens: dict[str, uuid.UUID] = {}

    def create_user(self, *, email: str, password: str, name: str) -> uuid.UUID:
        normalized = email.strip().lower()
        if normalized in self.ids_by_email:
            raise EmailExistsException(normalized)
        uid = uuid.uuid4()
        self.users_by_id[uid] = {
            "id": uid,
            "email": normalized,
            "name": name,
            "password_hash": f"hashed::{password}",
        }
        self.ids_by_email[normalized] = uid
        return uid

    def update_user_password(self, *, user_id: uuid.UUID, new_password: str) -> None:
        if user_id in self.users_by_id:
            self.users_by_id[user_id]["password_hash"] = f"hashed::{new_password}"

    def delete_user(self, user_id: uuid.UUID) -> None:
        self.deleted_user_ids.append(user_id)
        user = self.users_by_id.pop(user_id, None)
        if user:
            self.ids_by_email.pop(user["email"], None)

    def revoke_sessions_for_users(self, user_ids: list[uuid.UUID]) -> None:
        self.revoked_user_ids.extend(user_ids)
        for token, uid in list(self.valid_refresh_tokens.items()):
            if uid in user_ids:
                del self.valid_refresh_tokens[token]

    def sign_in_with_password(self, *, email: str, password: str) -> dict:
        uid = self.ids_by_email.get(email.strip().lower())
        user = self.users_by_id.get(uid) if uid else None
        if user is None or user["password_hash"] != f"hashed::{password}":
            raise UnauthorizedDomainException("Invalid email or password.")
        refresh = f"rt-{uuid.uuid4()}"
        self.valid_refresh_tokens[refresh] = user["id"]
        return {
            "access_token": _make_supabase_jwt(user["id"], user["email"]),
            "refresh_token": refresh,
            "token_type": "bearer",
            "expires_in": 1800,
            "user": {"id": str(user["id"]), "email": user["email"]},
        }

    def refresh_session(self, *, refresh_token: str) -> dict:
        uid = self.valid_refresh_tokens.get(refresh_token)
        if uid is None or uid not in self.users_by_id:
            raise UnauthorizedDomainException("Invalid or expired refresh token.")
        user = self.users_by_id[uid]
        new_refresh = f"rt-{uuid.uuid4()}"
        self.valid_refresh_tokens[new_refresh] = uid
        return {
            "access_token": _make_supabase_jwt(uid, user["email"]),
            "refresh_token": new_refresh,
            "token_type": "bearer",
            "expires_in": 1800,
            "user": {"id": str(uid), "email": user["email"]},
        }


class GuestPolicyAndArchitectureUnitTests(SimpleTestCase):
    def test_clean_architecture_boundaries_for_new_modules(self) -> None:
        base_dir = pathlib.Path(__file__).resolve().parent.parent
        forbidden = {"django", "rest_framework", "supabase", "infrastructure", "interface"}
        for rel in (
            ("application", "accounts", "uni_users.py"),
            ("application", "accounts", "auth_sessions.py"),
            ("domain", "accounts", "policies.py"),
        ):
            path = base_dir.joinpath(*rel)
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            imported: set[str] = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imported.update(alias.name.split(".")[0] for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                    imported.add(node.module.split(".")[0])
            self.assertTrue(imported.isdisjoint(forbidden), f"{path}: {imported & forbidden}")

    def test_guest_expiry_parsing_timezone_and_boundary_checks(self) -> None:
        now = datetime(2027, 1, 10, 12, 0, 0, tzinfo=UTC)

        # UTC and non-UTC offset normalized to UTC
        utc_dt = parse_and_validate_guest_expiry("2027-01-15T18:30:00Z", now_utc=now)
        self.assertEqual(utc_dt, datetime(2027, 1, 15, 18, 30, 0, tzinfo=UTC))

        ist_dt = parse_and_validate_guest_expiry("2027-01-10T18:00:00+05:30", now_utc=now)
        self.assertEqual(ist_dt, datetime(2027, 1, 10, 12, 30, 0, tzinfo=UTC))

        # Missing / empty / naive / invalid / past rejected
        for missing in (None, "", "   "):
            with self.assertRaises(ValidationDomainException) as ctx:
                parse_and_validate_guest_expiry(missing, now_utc=now)
            self.assertEqual(ctx.exception.code, "GUEST_EXPIRY_REQUIRED")

        for invalid in ("2027-01-15T18:30:00", "2027-01-15", "not-a-timestamp", "2027-01-10T12:00:00Z", "2027-01-01T00:00:00Z"):
            with self.assertRaises(ValidationDomainException) as ctx:
                parse_and_validate_guest_expiry(invalid, now_utc=now)
            self.assertEqual(ctx.exception.code, "INVALID_GUEST_EXPIRY")

        # Boundary: now < exp allowed; now == exp and now > exp rejected; missing exp rejected
        expires = datetime(2027, 1, 10, 13, 0, 0, tzinfo=UTC)
        ensure_guest_not_expired(role="GUEST", guest_expires_at=expires, now_utc=expires - timedelta(seconds=1))
        for boundary in (expires, expires + timedelta(seconds=1)):
            with self.assertRaises(GuestExpiredException):
                ensure_guest_not_expired(role="GUEST", guest_expires_at=expires, now_utc=boundary)
        with self.assertRaises(GuestExpiredException):
            ensure_guest_not_expired(role="GUEST", guest_expires_at=None, now_utc=now)

        # Non-guest role unaffected
        ensure_guest_not_expired(role="STUDENT", guest_expires_at=None, now_utc=now)

    def test_temporary_password_entropy_and_strength(self) -> None:
        generated = {generate_temporary_password() for _ in range(20)}
        self.assertEqual(len(generated), 20)
        for pw in generated:
            self.assertGreaterEqual(len(pw), 16)
            validate_password_strength(pw)


@override_settings(SUPABASE_JWT_SECRET=TEST_JWT_SECRET, SUPABASE_URL="", SECURE_SSL_REDIRECT=False)
class GuestProvisioningAndExpiryAPITests(APITestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with connection.cursor() as cursor:
            for ddl in _build_ddl_statements(connection.vendor == "postgresql"):
                cursor.execute(ddl)

    @classmethod
    def tearDownClass(cls):
        with connection.cursor() as cursor:
            if connection.vendor == "postgresql":
                cursor.execute("DROP TABLE IF EXISTS auth.users")
            for table in (
                "order_delay_logs",
                "order_security_audit_log",
                "admin_provisioning_audit_log",
                "strike_audit",
                "user_notifications",
                "user_devices",
                "user_favorites",
                "item_reviews",
                "order_otp_challenges",
                "order_items",
                "menu_items",
                "inv_daily_food",
                "inv_transactions",
                "inv_products",
                "canteen_daily_sequences",
                "canteen_tax_configs",
                "lunch_slot_configs",
                "orders",
                "canteens",
                "profiles",
                "tenant_settings",
                "tenants",
            ):
                cursor.execute(f"DROP TABLE IF EXISTS {table}")
        super().tearDownClass()

    def setUp(self) -> None:
        cache.clear()
        self.gateway = _FakeAuthAndSessionGateway()
        self.now_holder = [datetime.now(UTC)]

        self.uni_a = PublicTenant.objects.create(
            id=uuid.uuid4(),
            name="Uni Alpha",
            slug="uni-alpha",
            is_active=True,
        )
        PublicTenantSettings.objects.create(
            id=uuid.uuid4(),
            tenant=self.uni_a,
            display_name="Uni Alpha",
        )
        self.uni_b = PublicTenant.objects.create(
            id=uuid.uuid4(),
            name="Uni Beta",
            slug="uni-beta",
            is_active=True,
        )
        PublicTenantSettings.objects.create(
            id=uuid.uuid4(),
            tenant=self.uni_b,
            display_name="Uni Beta",
        )
        self.canteen_a = PublicCanteen.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.uni_a.id,
            name="Main Alpha Canteen",
            code="MAC",
            is_active=True,
        )

        self.admin_a_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=self.admin_a_id,
            name="Uni Alpha Admin",
            role="UNI_ADMIN",
            tenant_id=self.uni_a.id,
            must_change_password=False,
        )
        self.admin_a_token = _make_supabase_jwt(self.admin_a_id, "admin@alpha.edu")

        self.admin_b_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=self.admin_b_id,
            name="Uni Beta Admin",
            role="UNI_ADMIN",
            tenant_id=self.uni_b.id,
            must_change_password=False,
        )
        self.admin_b_token = _make_supabase_jwt(self.admin_b_id, "admin@beta.edu")

        self.student_a_id = self.gateway.create_user(
            email="student@alpha.edu",
            password="StudentPassword#123",
            name="Existing Student",
        )
        PublicProfile.objects.create(
            id=self.student_a_id,
            name="Existing Student",
            role="STUDENT",
            tenant_id=self.uni_a.id,
            must_change_password=False,
        )
        self.student_a_token = _make_supabase_jwt(self.student_a_id, "student@alpha.edu")

    @contextmanager
    def _patched_runtime(self):
        gateway = self.gateway
        now_fn = lambda: self.now_holder[0]

        def _fake_build_use_cases():
            from application.accounts.auth_sessions import MobileLoginUseCase, RefreshTokenUseCase
            from application.accounts.complete_password_setup import (
                CompleteFirstLoginPasswordSetupUseCase,
            )
            from application.accounts.uni_users import ProvisionUniUserUseCase
            from infrastructure.persistence.repositories import (
                DjangoAccountRepository,
                DjangoAuditLogRepository,
                DjangoTenantRepository,
            )
            from infrastructure.persistence.uow import DjangoUnitOfWork

            ucs = real_build_use_cases(auth_gateway=gateway)
            account_repo = DjangoAccountRepository()
            tenant_repo = DjangoTenantRepository()
            audit_repo = DjangoAuditLogRepository()
            ucs["uni_provision_user"] = ProvisionUniUserUseCase(
                DjangoUnitOfWork,
                account_repo,
                audit_repo,
                gateway,
                clock=now_fn,
            )
            ucs["mobile_login"] = MobileLoginUseCase(
                account_repo,
                tenant_repo,
                gateway,
                gateway,
                clock=now_fn,
            )
            ucs["refresh_token"] = RefreshTokenUseCase(
                account_repo,
                tenant_repo,
                gateway,
                gateway,
                clock=now_fn,
            )
            ucs["uni_complete_password_setup"] = CompleteFirstLoginPasswordSetupUseCase(
                DjangoUnitOfWork,
                account_repo,
                audit_repo,
                gateway,
                clock=now_fn,
            )
            return ucs

        with (
            patch("interface.v1.container.build_use_cases", side_effect=_fake_build_use_cases),
            patch("interface.api.v1.uni_admin.account_views.build_use_cases", side_effect=_fake_build_use_cases),
            patch("interface.v1.auth_views.build_use_cases", side_effect=_fake_build_use_cases),
            patch("infrastructure.auth.authentication.timezone.now", side_effect=now_fn),
        ):
            yield

    def _auth(self, token: str | None) -> None:
        if token is None:
            self.client.credentials()
        else:
            self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

    def test_guest_provisioning_validation_security_and_directory_isolation(self) -> None:
        with self._patched_runtime():
            self._auth(self.admin_a_token)
            future_iso = (self.now_holder[0] + timedelta(hours=4)).isoformat().replace("+00:00", "Z")

            # Missing / empty / naive / invalid / past expiry rejections
            bad_payloads = [
                ({"email": "g1@alpha.edu", "name": "G1", "role": "GUEST"}, "GUEST_EXPIRY_REQUIRED"),
                ({"email": "g1@alpha.edu", "name": "G1", "role": "GUEST", "guest_expires_at": None}, "GUEST_EXPIRY_REQUIRED"),
                ({"email": "g1@alpha.edu", "name": "G1", "role": "GUEST", "guest_expires_at": "   "}, "GUEST_EXPIRY_REQUIRED"),
                ({"email": "g1@alpha.edu", "name": "G1", "role": "GUEST", "guest_expires_at": "bad-date"}, "INVALID_GUEST_EXPIRY"),
                ({"email": "g1@alpha.edu", "name": "G1", "role": "GUEST", "guest_expires_at": "2027-01-15T18:30:00"}, "INVALID_GUEST_EXPIRY"),
                (
                    {
                        "email": "g1@alpha.edu",
                        "name": "G1",
                        "role": "GUEST",
                        "guest_expires_at": (self.now_holder[0] - timedelta(minutes=5)).isoformat(),
                    },
                    "INVALID_GUEST_EXPIRY",
                ),
            ]
            for payload, expected_code in bad_payloads:
                resp = self.client.post("/api/v1/uni-admin/users/", payload, format="json")
                self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST, msg=resp.data)
                self.assertEqual(resp.data["code"], expected_code)

            # Successful Guest provisioning using PRD payload shape + verify no password in logs
            captured_logs: list[str] = []

            class _CaptureHandler(logging.Handler):
                def emit(self, record: logging.LogRecord) -> None:
                    captured_logs.append(self.format(record))

            capture_handler = _CaptureHandler()
            root_logger = logging.getLogger()
            root_logger.addHandler(capture_handler)
            try:
                created = self.client.post(
                    "/api/v1/uni-admin/users/",
                    {
                        "username": "guest_student_001",
                        "email": "guest001@alpha.edu",
                        "first_name": "Guest",
                        "last_name": "Student",
                        "role": "GUEST",
                        "guest_expires_at": future_iso,
                    },
                    format="json",
                )
            finally:
                root_logger.removeHandler(capture_handler)

            self.assertEqual(created.status_code, status.HTTP_201_CREATED, msg=created.data)
            self.assertEqual(created.data["role"], "GUEST")
            self.assertTrue(created.data["must_change_password"])
            self.assertIsNotNone(created.data["guest_expires_at"])
            temp_password = created.data["temporary_password"]
            self.assertNotIn(temp_password, "\n".join(captured_logs))
            validate_password_strength(temp_password)
            guest_id = uuid.UUID(str(created.data["id"]))

            # Password is hashed in auth gateway, never stored plaintext in profile
            self.assertTrue(self.gateway.users_by_id[guest_id]["password_hash"].startswith("hashed::"))
            self.assertNotIn(temp_password, str(PublicProfile.objects.filter(id=guest_id).values().first()))

            # Audit log recorded GUEST_PROVISIONED
            audit = PublicAdminProvisioningAuditLog.objects.filter(
                tenant_id=self.uni_a.id,
                target_user_id=guest_id,
                action="GUEST_PROVISIONED",
            ).first()
            self.assertIsNotNone(audit)

            # Duplicate provisioning retry returns 409 EMAIL_EXISTS with no password leaked
            dup = self.client.post(
                "/api/v1/uni-admin/users/",
                {
                    "email": "guest001@alpha.edu",
                    "name": "Guest Again",
                    "role": "GUEST",
                    "guest_expires_at": future_iso,
                },
                format="json",
            )
            self.assertEqual(dup.status_code, status.HTTP_409_CONFLICT)
            self.assertNotIn("temporary_password", dup.data)

            # Provision a Student (non-Guest) -> guest_expires_at stays None
            student_created = self.client.post(
                "/api/v1/uni-admin/users/",
                {"email": "newstudent@alpha.edu", "name": "New Student", "role": "STUDENT"},
                format="json",
            )
            self.assertEqual(student_created.status_code, status.HTTP_201_CREATED)
            self.assertEqual(student_created.data["role"], "STUDENT")
            self.assertIsNone(student_created.data["guest_expires_at"])

            # Cross-university provisioning & directory tampering blocked (403)
            for payload in (
                {"email": "g2@alpha.edu", "name": "G2", "role": "GUEST", "guest_expires_at": future_iso, "tenant_id": str(self.uni_b.id)},
                {"email": "g2@alpha.edu", "name": "G2", "role": "GUEST", "guest_expires_at": future_iso, "tenant_slug": "uni-beta"},
            ):
                blocked = self.client.post("/api/v1/uni-admin/users/", payload, format="json")
                self.assertEqual(blocked.status_code, status.HTTP_403_FORBIDDEN)

            # Provision a Guest under Uni B as Uni B admin
            self._auth(self.admin_b_token)
            b_guest = self.client.post(
                "/api/v1/uni-admin/users/",
                {"email": "guest@beta.edu", "name": "Beta Guest", "role": "GUEST", "guest_expires_at": future_iso},
                format="json",
            )
            self.assertEqual(b_guest.status_code, status.HTTP_201_CREATED)

            # Unauthorized roles cannot provision
            for unauth_token in (self.student_a_token, created.data["id"]):
                if unauth_token == self.student_a_token:
                    self._auth(unauth_token)
                else:
                    self._auth(_make_supabase_jwt(guest_id, "guest001@alpha.edu"))
                r_forbid = self.client.post(
                    "/api/v1/uni-admin/users/",
                    {"email": "g3@alpha.edu", "name": "G3", "role": "GUEST", "guest_expires_at": future_iso},
                    format="json",
                )
                self.assertEqual(r_forbid.status_code, status.HTTP_403_FORBIDDEN)

            # Directory for Uni A includes guest001 + guest_expires_at, filters role=GUEST, excludes passwords & Uni B users
            self._auth(self.admin_a_token)
            dir_all = self.client.get("/api/v1/uni-admin/users/")
            self.assertEqual(dir_all.status_code, status.HTTP_200_OK)
            ids_a = {str(row["id"]) for row in dir_all.data["results"]}
            self.assertIn(str(guest_id), ids_a)
            self.assertNotIn(str(b_guest.data["id"]), ids_a)
            for row in dir_all.data["results"]:
                self.assertNotIn("temporary_password", row)

            dir_guests = self.client.get("/api/v1/uni-admin/users/?role=GUEST")
            self.assertEqual(dir_guests.status_code, status.HTTP_200_OK)
            self.assertEqual(len(dir_guests.data["results"]), 1)
            self.assertEqual(dir_guests.data["results"][0]["role"], "GUEST")
            self.assertIsNotNone(dir_guests.data["results"][0]["guest_expires_at"])

            # Cross-university directory query parameter rejected
            cross_dir = self.client.get(f"/api/v1/uni-admin/users/?tenant_id={self.uni_b.id}")
            self.assertEqual(cross_dir.status_code, status.HTTP_403_FORBIDDEN)

    def test_guest_lifecycle_login_password_rotation_refresh_and_expiry_with_frozen_clock(self) -> None:
        with self._patched_runtime():
            self._auth(self.admin_a_token)
            expiry_time = self.now_holder[0] + timedelta(hours=2)
            created = self.client.post(
                "/api/v1/uni-admin/users/",
                {
                    "username": "guest_lifecycle_01",
                    "email": "lifecycle@alpha.edu",
                    "first_name": "Temp",
                    "last_name": "Guest",
                    "role": "GUEST",
                    "guest_expires_at": expiry_time.isoformat(),
                },
                format="json",
            )
            self.assertEqual(created.status_code, status.HTTP_201_CREATED)
            guest_id = uuid.UUID(str(created.data["id"]))
            temp_pw = created.data["temporary_password"]

            # 1. Eligible Guest logs in with temporary password -> receives tokens + must_change_password=True
            self._auth(None)
            login_ok = self.client.post(
                "/api/v1/auth/login/",
                {"email": "lifecycle@alpha.edu", "password": temp_pw},
                format="json",
            )
            self.assertEqual(login_ok.status_code, status.HTTP_200_OK, msg=login_ok.data)
            access_token = login_ok.data["access_token"]
            refresh_token = login_ok.data["refresh_token"]
            self.assertTrue(login_ok.data["user"]["must_change_password"])

            # 2. Protected app endpoints blocked while must_change_password=True (403)
            self._auth(access_token)
            blocked_app = self.client.get("/api/v1/favorites/")
            self.assertEqual(blocked_app.status_code, status.HTTP_403_FORBIDDEN)
            self.assertEqual(blocked_app.data["code"], "FORBIDDEN")

            # 3. Password change allowed for non-expired Guest, clears flag, does NOT extend expiry
            pw_resp = self.client.post(
                "/api/v1/accounts/complete-password-setup",
                {"new_password": "NewStrongPassword#2027"},
                format="json",
            )
            self.assertEqual(pw_resp.status_code, status.HTTP_200_OK, msg=pw_resp.data)
            self.assertFalse(pw_resp.data["must_change_password"])
            profile = PublicProfile.objects.get(id=guest_id)
            self.assertFalse(profile.must_change_password)
            self.assertEqual(profile.guest_expires_at.astimezone(UTC), expiry_time.astimezone(UTC))

            # 4. After password setup (and before expiry), Guest accesses protected endpoints & refreshes token
            ok_fav = self.client.get("/api/v1/favorites/")
            self.assertEqual(ok_fav.status_code, status.HTTP_200_OK)

            self._auth(None)
            refreshed = self.client.post(
                "/api/v1/auth/refresh/",
                {"refresh_token": refresh_token},
                format="json",
            )
            self.assertEqual(refreshed.status_code, status.HTTP_200_OK, msg=refreshed.data)
            fresh_access = refreshed.data["access_token"]
            fresh_refresh = refreshed.data["refresh_token"]

            # 5. Advance frozen clock right onto guest_expires_at boundary -> EVERYTHING rejects (401 GUEST_EXPIRED)
            self.now_holder[0] = expiry_time

            # Existing issued access token immediately stops working across endpoints
            self._auth(fresh_access)
            for path in ("/api/v1/accounts/me", "/api/v1/favorites/"):
                expired_resp = self.client.get(path)
                self.assertEqual(expired_resp.status_code, status.HTTP_401_UNAUTHORIZED, msg=path)
                self.assertEqual(expired_resp.data["code"], "GUEST_EXPIRED")

            # Even password change is rejected once expired
            expired_pw = self.client.post(
                "/api/v1/accounts/complete-password-setup",
                {"new_password": "AnotherPassword#2027"},
                format="json",
            )
            self.assertEqual(expired_pw.status_code, status.HTTP_401_UNAUTHORIZED)
            self.assertEqual(expired_pw.data["code"], "GUEST_EXPIRED")

            # Refresh after expiry rejected with GUEST_EXPIRED and revokes active sessions
            self._auth(None)
            expired_refresh = self.client.post(
                "/api/v1/auth/refresh/",
                {"refresh_token": fresh_refresh},
                format="json",
            )
            self.assertEqual(expired_refresh.status_code, status.HTTP_401_UNAUTHORIZED)
            self.assertEqual(expired_refresh.data["code"], "GUEST_EXPIRED")
            self.assertNotIn("access_token", expired_refresh.data)
            self.assertIn(guest_id, self.gateway.revoked_user_ids)

            # Login after expiry rejected with NO tokens returned
            expired_login = self.client.post(
                "/api/v1/auth/login/",
                {"email": "lifecycle@alpha.edu", "password": "NewStrongPassword#2027"},
                format="json",
            )
            self.assertEqual(expired_login.status_code, status.HTTP_401_UNAUTHORIZED)
            self.assertEqual(expired_login.data["code"], "GUEST_EXPIRED")
            self.assertNotIn("access_token", expired_login.data)
            self.assertNotIn("refresh_token", expired_login.data)

            # 6. Guest with missing expiry (NULL) is rejected on protected endpoint & login
            broken_guest_id = self.gateway.create_user(
                email="broken-guest@alpha.edu",
                password="BrokenGuest#123",
                name="Broken Guest",
            )
            PublicProfile.objects.create(
                id=broken_guest_id,
                name="Broken Guest",
                role="GUEST",
                tenant_id=self.uni_a.id,
                must_change_password=False,
                guest_expires_at=None,
            )
            self._auth(_make_supabase_jwt(broken_guest_id, "broken-guest@alpha.edu"))
            self.assertEqual(self.client.get("/api/v1/favorites/").status_code, status.HTTP_401_UNAUTHORIZED)
            self._auth(None)
            self.assertEqual(
                self.client.post(
                    "/api/v1/auth/login/",
                    {"email": "broken-guest@alpha.edu", "password": "BrokenGuest#123"},
                    format="json",
                ).status_code,
                status.HTTP_401_UNAUTHORIZED,
            )

            # 7. Existing non-Guest Student login, refresh, and API access stay completely unaffected
            cache.clear()
            student_login = self.client.post(
                "/api/v1/auth/login/",
                {"email": "student@alpha.edu", "password": "StudentPassword#123"},
                format="json",
            )
            self.assertEqual(student_login.status_code, status.HTTP_200_OK)
            student_refresh = self.client.post(
                "/api/v1/auth/refresh/",
                {"refresh_token": student_login.data["refresh_token"]},
                format="json",
            )
            self.assertEqual(student_refresh.status_code, status.HTTP_200_OK)
            self._auth(student_refresh.data["access_token"])
            self.assertEqual(self.client.get("/api/v1/favorites/").status_code, status.HTTP_200_OK)

    def test_uni_admin_users_pagination_empty_errors_and_json_500_handler(self) -> None:
        from domain.common.exceptions import UpstreamAuthException

        # Unauthenticated rejected -> 401
        self._auth(None)
        self.assertEqual(
            self.client.get("/api/v1/uni-admin/users?page=1").status_code,
            status.HTTP_401_UNAUTHORIZED,
        )

        # Student role rejected -> 403
        self._auth(_make_supabase_jwt(self.student_a_id, "student@alpha.edu"))
        self.assertEqual(
            self.client.get("/api/v1/uni-admin/users?page=1").status_code,
            status.HTTP_403_FORBIDDEN,
        )

        # Valid GET with ?page=1 -> 200
        self._auth(self.admin_a_token)
        ok_list = self.client.get("/api/v1/uni-admin/users?page=1")
        self.assertEqual(ok_list.status_code, status.HTTP_200_OK)
        self.assertEqual(ok_list.data["page"], 1)

        # Empty filtered directory -> 200 with empty results
        empty_list = self.client.get("/api/v1/uni-admin/users?page=1&q=no-such-user-xyz")
        self.assertEqual(empty_list.status_code, status.HTTP_200_OK)
        self.assertEqual(empty_list.data["count"], 0)
        self.assertEqual(empty_list.data["results"], [])

        # Invalid pagination -> 400 (never 500 Negative indexing)
        for bad_qs in ("page=0", "page=-1", "page=abc", "page_size=0", "page_size=101"):
            bad_resp = self.client.get(f"/api/v1/uni-admin/users?{bad_qs}")
            self.assertEqual(bad_resp.status_code, status.HTTP_400_BAD_REQUEST)

        # Duplicate email on POST -> 409 EMAIL_EXISTS
        from domain.common.exceptions import EmailExistsException

        with (
            patch.object(self.gateway, "create_user", side_effect=EmailExistsException("student@alpha.edu")),
            patch("interface.v1.container.SupabaseAdminClient", return_value=self.gateway),
        ):
            dup_resp = self.client.post(
                "/api/v1/uni-admin/users",
                {"email": "student@alpha.edu", "name": "Dup Student", "role": "STUDENT"},
                format="json",
            )
        self.assertEqual(dup_resp.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(dup_resp.data["code"], "EMAIL_EXISTS")

        # Supabase Auth failure on POST -> 502 UPSTREAM_AUTH_ERROR, no profile created
        before_count = PublicProfile.objects.count()
        with (
            patch.object(self.gateway, "create_user", side_effect=UpstreamAuthException("Supabase unavailable")),
            patch("interface.v1.container.SupabaseAdminClient", return_value=self.gateway),
        ):
            gw_resp = self.client.post(
                "/api/v1/uni-admin/users",
                {"email": "newstudent@alpha.edu", "name": "New Student", "role": "STUDENT"},
                format="json",
            )
        self.assertEqual(gw_resp.status_code, status.HTTP_502_BAD_GATEWAY)
        self.assertEqual(PublicProfile.objects.count(), before_count)

        # Root handler500 returns JSON instead of HTML 500
        from django.test import RequestFactory
        from config.security import json_500_handler

        resp_500 = json_500_handler(RequestFactory().get("/api/v1/uni-admin/users?page=1"))
        self.assertEqual(resp_500.status_code, 500)
        self.assertEqual(resp_500["Content-Type"], "application/json")
