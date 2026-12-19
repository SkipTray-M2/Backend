"""Unit and API integration tests for Dev 4: Counter Handover & Live Kitchen Menu Controls."""

from __future__ import annotations

import unittest
from datetime import UTC, datetime, timedelta
from typing import Self
from uuid import uuid4

import jwt
from django.db import connection
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from application.canteens.tag_special import (
    ActorContext,
    CrossCanteenAccessError,
    InvalidSpecialConfigError,
    MenuItemNotFoundError,
    MenuItemSnapshot,
    TagItemAsSpecial,
    TagItemAsSpecialCommand,
)
from application.canteens.toggle_sold_out import (
    ToggleItemSoldOut,
    ToggleItemSoldOutCommand,
)
from application.orders.override_collection import (
    ManualCollectionOverride,
    ManualCollectionOverrideCommand,
)
from application.orders.reset_otp import ResetOTPAttempts, ResetOTPAttemptsCommand
from application.orders.verify_pickup import (
    HandoverActor,
    HandoverError,
    OrderSnapshot,
    OtpChallengeSnapshot,
    VerifyPickup,
    VerifyPickupCommand,
)
from domain.orders.otp_verifier import compute_otp_digest, verify_otp_hmac
from infrastructure.persistence.models import (
    PublicCanteen,
    PublicHandoverOrder,
    PublicOrderCollectionOverride,
    PublicOrderOtpChallenge,
    PublicOrderSecurityAuditLog,
    PublicProfile,
    PublicQuickMenuItem,
    PublicTenant,
)

TEST_JWT_SECRET = "test-only-hs256-secret-32-bytes-minimum!"
TEST_OTP_SECRET = "test-only-otp-hmac-secret-32-bytes!"


def _make_supabase_jwt(user_id, email: str = "staff@skiptray.com") -> str:
    now = datetime.now(tz=UTC)
    payload = {
        "sub": str(user_id),
        "email": email,
        "aud": "authenticated",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=30)).timestamp()),
    }
    return jwt.encode(payload, TEST_JWT_SECRET, algorithm="HS256")


def _build_dev4_ddl(is_postgres: bool) -> list[str]:
    uuid_type = "UUID" if is_postgres else "TEXT"
    dt_type = "TIMESTAMPTZ" if is_postgres else "TEXT"
    inet_type = "INET" if is_postgres else "TEXT"
    json_type = "JSONB" if is_postgres else "TEXT"
    json_default = "'{}'::jsonb" if is_postgres else "'{}'"

    return [
        f"""
        CREATE TABLE IF NOT EXISTS tenants (
            id {uuid_type} PRIMARY KEY,
            name TEXT NOT NULL,
            slug TEXT NOT NULL UNIQUE,
            is_active BOOLEAN NOT NULL DEFAULT TRUE,
            created_at {dt_type} NOT NULL,
            updated_at {dt_type} NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS profiles (
            id {uuid_type} PRIMARY KEY,
            name TEXT NOT NULL,
            id_number TEXT NULL,
            department TEXT NULL,
            phone_number TEXT NULL,
            role TEXT NOT NULL DEFAULT 'STUDENT',
            strike_count INTEGER NOT NULL DEFAULT 0,
            suspended_until {dt_type} NULL,
            tenant_id {uuid_type} NULL,
            canteen_id {uuid_type} NULL,
            avatar_url TEXT NULL,
            must_change_password BOOLEAN NOT NULL DEFAULT FALSE,
            guest_expires_at {dt_type} NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS canteens (
            id {uuid_type} PRIMARY KEY,
            tenant_id {uuid_type} NOT NULL,
            name TEXT NOT NULL,
            code TEXT NULL,
            is_active BOOLEAN NOT NULL DEFAULT TRUE
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS menu_items (
            id {uuid_type} PRIMARY KEY,
            tenant_id {uuid_type} NOT NULL,
            canteen_id {uuid_type} NOT NULL,
            name TEXT NOT NULL,
            short_description TEXT NULL,
            is_special BOOLEAN NOT NULL DEFAULT FALSE,
            special_tag TEXT NULL,
            special_expires_at {dt_type} NULL,
            is_sold_out BOOLEAN NOT NULL DEFAULT FALSE,
            updated_at {dt_type} NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS orders (
            id {uuid_type} PRIMARY KEY,
            tenant_id {uuid_type} NOT NULL,
            canteen_id {uuid_type} NOT NULL,
            user_id {uuid_type} NOT NULL,
            status TEXT NOT NULL,
            collected_at {dt_type} NULL,
            otp_used_at {dt_type} NULL,
            created_at {dt_type} NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS order_otp_challenges (
            id {uuid_type} PRIMARY KEY,
            order_id {uuid_type} NOT NULL,
            user_id {uuid_type} NOT NULL,
            tenant_id {uuid_type} NOT NULL,
            canteen_id {uuid_type} NOT NULL,
            otp_hash TEXT NULL,
            created_at {dt_type} NOT NULL,
            expires_at {dt_type} NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            max_attempts INTEGER NOT NULL DEFAULT 5,
            resend_available_at {dt_type} NOT NULL,
            status TEXT NOT NULL DEFAULT 'ACTIVE',
            verified_at {dt_type} NULL,
            verified_by {uuid_type} NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS order_collection_overrides (
            id {uuid_type} PRIMARY KEY,
            order_id {uuid_type} NOT NULL,
            tenant_id {uuid_type} NOT NULL,
            canteen_id {uuid_type} NOT NULL,
            overridden_by {uuid_type} NOT NULL,
            reason TEXT NOT NULL,
            created_at {dt_type} NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS order_security_audit_log (
            id {uuid_type} PRIMARY KEY,
            tenant_id {uuid_type} NOT NULL,
            canteen_id {uuid_type} NOT NULL,
            order_id {uuid_type} NOT NULL,
            actor_id {uuid_type} NOT NULL,
            action_type TEXT NOT NULL,
            attempt_count INTEGER NOT NULL DEFAULT 0,
            ip_address {inet_type} NULL,
            metadata {json_type} NOT NULL DEFAULT {json_default},
            created_at {dt_type} NOT NULL
        )
        """,
    ]


class _FakeUnitOfWork:
    def __init__(self) -> None:
        self.committed = False
        self.rolled_back = False

    def __enter__(self) -> Self:
        self.committed = False
        self.rolled_back = False
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if exc_type is None:
            self.committed = True
        else:
            self.rolled_back = True


class _InMemoryMenuRepo:
    def __init__(self, items=None) -> None:
        self.items = items or {}

    def get_for_update(self, item_id):
        return self.items.get(item_id)

    def update_special(
        self,
        item_id,
        *,
        is_special: bool,
        special_tag: str | None,
        special_expires_at: datetime | None,
        updated_at: datetime,
    ) -> MenuItemSnapshot:
        cur = self.items[item_id]
        updated = MenuItemSnapshot(
            id=cur.id,
            tenant_id=cur.tenant_id,
            canteen_id=cur.canteen_id,
            name=cur.name,
            is_special=is_special,
            special_tag=special_tag,
            special_expires_at=special_expires_at,
            is_sold_out=cur.is_sold_out,
        )
        self.items[item_id] = updated
        return updated

    def update_sold_out(
        self,
        item_id,
        *,
        is_sold_out: bool,
        updated_at: datetime,
    ) -> MenuItemSnapshot:
        cur = self.items[item_id]
        updated = MenuItemSnapshot(
            id=cur.id,
            tenant_id=cur.tenant_id,
            canteen_id=cur.canteen_id,
            name=cur.name,
            is_special=cur.is_special,
            special_tag=cur.special_tag,
            special_expires_at=cur.special_expires_at,
            is_sold_out=is_sold_out,
        )
        self.items[item_id] = updated
        return updated


class _InMemoryHandoverRepo:
    def __init__(self, orders=None, challenges=None) -> None:
        self.orders = orders or {}
        self.challenges = challenges or {}
        self.overrides = []
        self.audit_logs = []

    def get_order_for_update(self, order_id):
        return self.orders.get(order_id)

    def get_active_challenge_for_update(self, order_id):
        matches = [c for c in self.challenges.values() if c.order_id == order_id]
        if not matches:
            return None
        active = [c for c in matches if c.status == "ACTIVE"]
        return active[-1] if active else matches[-1]

    def get_latest_challenge_for_update(self, order_id):
        matches = [c for c in self.challenges.values() if c.order_id == order_id]
        return matches[-1] if matches else None

    def list_ready_challenges_for_canteen(self, *, canteen_id, tenant_id):
        ready_ids = {
            oid
            for oid, order in self.orders.items()
            if order.canteen_id == canteen_id
            and order.tenant_id == tenant_id
            and order.status == "READY"
        }
        latest_by_order = {}
        for ch in self.challenges.values():
            if ch.order_id in ready_ids and ch.status == "ACTIVE":
                latest_by_order[ch.order_id] = ch
        return list(latest_by_order.values())

    def mark_order_collected(self, order_id, *, collected_at, otp_used_at):
        cur = self.orders[order_id]
        updated = OrderSnapshot(
            id=cur.id,
            tenant_id=cur.tenant_id,
            canteen_id=cur.canteen_id,
            status="COLLECTED",
            collected_at=collected_at,
            otp_used_at=otp_used_at,
        )
        self.orders[order_id] = updated
        return updated

    def mark_challenge_verified(self, challenge_id, *, verified_at, verified_by):
        cur = self.challenges[challenge_id]
        updated = OtpChallengeSnapshot(
            id=cur.id,
            order_id=cur.order_id,
            otp_hash=cur.otp_hash,
            status="VERIFIED",
            attempts=cur.attempts,
            max_attempts=cur.max_attempts,
            expires_at=cur.expires_at,
        )
        self.challenges[challenge_id] = updated
        return updated

    def update_challenge_attempts(self, challenge_id, *, attempts, status):
        cur = self.challenges[challenge_id]
        updated = OtpChallengeSnapshot(
            id=cur.id,
            order_id=cur.order_id,
            otp_hash=cur.otp_hash,
            status=status,
            attempts=attempts,
            max_attempts=cur.max_attempts,
            expires_at=cur.expires_at,
        )
        self.challenges[challenge_id] = updated
        return updated

    def insert_collection_override(
        self, *, order_id, tenant_id, canteen_id, actor_id, reason, created_at
    ):
        self.overrides.append(
            {
                "order_id": order_id,
                "tenant_id": tenant_id,
                "canteen_id": canteen_id,
                "actor_id": actor_id,
                "reason": reason,
                "created_at": created_at,
            }
        )

    def log_security_audit(
        self,
        *,
        order_id,
        tenant_id,
        canteen_id,
        actor_id,
        action_type,
        attempt_count,
        ip_address,
        metadata,
        created_at,
    ):
        self.audit_logs.append(
            {
                "order_id": order_id,
                "tenant_id": tenant_id,
                "canteen_id": canteen_id,
                "actor_id": actor_id,
                "action_type": action_type,
                "attempt_count": attempt_count,
                "ip_address": ip_address,
                "metadata": metadata,
                "created_at": created_at,
            }
        )


class QuickMenuUseCaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.now = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)
        self.tenant_id = uuid4()
        self.canteen_id = uuid4()
        self.item_id = uuid4()
        self.actor = ActorContext(
            user_id=uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            role="STAFF",
        )
        self.item = MenuItemSnapshot(
            id=self.item_id,
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            name="Masala Dosa",
            is_special=False,
            special_tag=None,
            special_expires_at=None,
            is_sold_out=False,
        )
        self.uow = _FakeUnitOfWork()
        self.repo = _InMemoryMenuRepo({self.item_id: self.item})

    def test_tag_special_validation_and_clear(self) -> None:
        uc = TagItemAsSpecial(lambda: self.uow, self.repo, clock=lambda: self.now)
        expires = self.now + timedelta(hours=3)
        res = uc.execute(
            TagItemAsSpecialCommand(
                item_id=self.item_id,
                actor=self.actor,
                is_special=True,
                special_tag="  Chef's Pick  ",
                special_expires_at=expires,
            )
        )
        self.assertTrue(self.uow.committed)
        self.assertTrue(res.is_special)
        self.assertEqual(res.special_tag, "Chef's Pick")

        with self.assertRaises(InvalidSpecialConfigError):
            uc.execute(
                TagItemAsSpecialCommand(
                    item_id=self.item_id,
                    actor=self.actor,
                    is_special=True,
                    special_tag="x" * 33,
                    special_expires_at=expires,
                )
            )

        with self.assertRaises(InvalidSpecialConfigError):
            uc.execute(
                TagItemAsSpecialCommand(
                    item_id=self.item_id,
                    actor=self.actor,
                    is_special=True,
                    special_tag="Expired",
                    special_expires_at=self.now - timedelta(minutes=1),
                )
            )

        cleared = uc.execute(
            TagItemAsSpecialCommand(
                item_id=self.item_id, actor=self.actor, is_special=False
            )
        )
        self.assertFalse(cleared.is_special)
        self.assertIsNone(cleared.special_tag)

    def test_toggle_sold_out_and_cross_canteen_guards(self) -> None:
        uc = ToggleItemSoldOut(lambda: self.uow, self.repo, clock=lambda: self.now)
        res = uc.execute(
            ToggleItemSoldOutCommand(item_id=self.item_id, actor=self.actor)
        )
        self.assertTrue(res.is_sold_out)

        other = ActorContext(
            user_id=uuid4(), tenant_id=self.tenant_id, canteen_id=uuid4(), role="STAFF"
        )
        with self.assertRaises(CrossCanteenAccessError):
            uc.execute(ToggleItemSoldOutCommand(item_id=self.item_id, actor=other))

        with self.assertRaises(MenuItemNotFoundError):
            uc.execute(ToggleItemSoldOutCommand(item_id=uuid4(), actor=self.actor))


class HandoverUseCaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.now = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
        self.tenant_id = uuid4()
        self.canteen_id = uuid4()
        self.order_id = uuid4()
        self.challenge_id = uuid4()
        self.otp_code = "048291"
        salt = "salt123"
        digest = compute_otp_digest(
            TEST_OTP_SECRET, salt=salt, order_id=self.order_id, otp_code=self.otp_code
        )
        self.stored_hash = f"{salt}${digest}"
        self.staff = HandoverActor(
            user_id=uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            role="STAFF",
        )
        self.admin = HandoverActor(
            user_id=uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            role="CANTEEN_ADMIN",
        )
        self.uow = _FakeUnitOfWork()
        self.repo = _InMemoryHandoverRepo(
            orders={
                self.order_id: OrderSnapshot(
                    id=self.order_id,
                    tenant_id=self.tenant_id,
                    canteen_id=self.canteen_id,
                    status="READY",
                )
            },
            challenges={
                self.challenge_id: OtpChallengeSnapshot(
                    id=self.challenge_id,
                    order_id=self.order_id,
                    otp_hash=self.stored_hash,
                    status="ACTIVE",
                    attempts=0,
                    max_attempts=5,
                    expires_at=self.now + timedelta(minutes=5),
                )
            },
        )

    def test_hmac_verifier(self) -> None:
        self.assertTrue(
            verify_otp_hmac(
                secret_key=TEST_OTP_SECRET,
                stored_otp_hash=self.stored_hash,
                order_id=self.order_id,
                submitted_otp=self.otp_code,
            )
        )
        self.assertFalse(
            verify_otp_hmac(
                secret_key=TEST_OTP_SECRET,
                stored_otp_hash=self.stored_hash,
                order_id=self.order_id,
                submitted_otp="999999",
            )
        )

    def test_verify_mismatch_commits_and_locks_then_admin_resets(self) -> None:
        verify_uc = VerifyPickup(
            lambda: self.uow, self.repo, TEST_OTP_SECRET, clock=lambda: self.now
        )
        for rem in (4, 3, 2, 1):
            with self.assertRaises(HandoverError) as ctx:
                verify_uc.execute(
                    VerifyPickupCommand(
                        order_id=self.order_id, otp_code="111111", actor=self.staff
                    )
                )
            self.assertTrue(self.uow.committed)
            self.assertEqual(ctx.exception.http_status, 422)
            self.assertEqual(ctx.exception.extra["attempts_remaining"], rem)

        with self.assertRaises(HandoverError) as lock_ctx:
            verify_uc.execute(
                VerifyPickupCommand(
                    order_id=self.order_id, otp_code="111111", actor=self.staff
                )
            )
        self.assertTrue(self.uow.committed)
        self.assertEqual(lock_ctx.exception.http_status, 423)
        self.assertEqual(self.repo.challenges[self.challenge_id].status, "LOCKED")

        reset_uc = ResetOTPAttempts(lambda: self.uow, self.repo, clock=lambda: self.now)
        with self.assertRaises(HandoverError):
            reset_uc.execute(
                ResetOTPAttemptsCommand(order_id=self.order_id, actor=self.staff)
            )

        reset_res = reset_uc.execute(
            ResetOTPAttemptsCommand(order_id=self.order_id, actor=self.admin)
        )
        self.assertEqual(reset_res.status, "ACTIVE")
        self.assertEqual(reset_res.attempts, 0)

        ok_res = verify_uc.execute(
            VerifyPickupCommand(
                order_id=self.order_id, otp_code=self.otp_code, actor=self.staff
            )
        )
        self.assertEqual(ok_res.status, "COLLECTED")
        self.assertEqual(
            self.repo.audit_logs[-1]["action_type"], "VERIFICATION_SUCCESS"
        )

    def test_otp_only_two_step_preview_then_confirm(self) -> None:
        verify_uc = VerifyPickup(
            lambda: self.uow, self.repo, TEST_OTP_SECRET, clock=lambda: self.now
        )
        preview = verify_uc.execute(
            VerifyPickupCommand(
                order_id=None,
                otp_code=self.otp_code,
                actor=self.staff,
                preview_only=True,
            )
        )
        self.assertEqual(preview.order_id, self.order_id)
        self.assertEqual(preview.status, "READY")
        self.assertIsNone(preview.collected_at)
        self.assertEqual(self.repo.orders[self.order_id].status, "READY")
        self.assertEqual(self.repo.challenges[self.challenge_id].status, "ACTIVE")

        with self.assertRaises(HandoverError) as bad_ctx:
            verify_uc.execute(
                VerifyPickupCommand(
                    order_id=None,
                    otp_code="999999",
                    actor=self.staff,
                    preview_only=True,
                )
            )
        self.assertEqual(bad_ctx.exception.http_status, 422)

        confirmed = verify_uc.execute(
            VerifyPickupCommand(
                order_id=preview.order_id,
                otp_code=self.otp_code,
                actor=self.staff,
                preview_only=False,
            )
        )
        self.assertEqual(confirmed.status, "COLLECTED")
        self.assertEqual(self.repo.orders[self.order_id].status, "COLLECTED")
        self.assertEqual(self.repo.challenges[self.challenge_id].status, "VERIFIED")

    def test_manual_override_validation_and_audit(self) -> None:
        uc = ManualCollectionOverride(
            lambda: self.uow, self.repo, clock=lambda: self.now
        )
        with self.assertRaises(HandoverError) as short_ctx:
            uc.execute(
                ManualCollectionOverrideCommand(
                    order_id=self.order_id, reason="ok", actor=self.staff
                )
            )
        self.assertEqual(short_ctx.exception.http_status, 400)

        res = uc.execute(
            ManualCollectionOverrideCommand(
                order_id=self.order_id,
                reason="Phone dead at pickup counter",
                actor=self.staff,
            )
        )
        self.assertEqual(res.status, "COLLECTED")
        self.assertEqual(len(self.repo.overrides), 1)
        self.assertEqual(self.repo.audit_logs[-1]["action_type"], "COLLECTION_OVERRIDE")


@override_settings(
    SUPABASE_JWT_SECRET=TEST_JWT_SECRET,
    SUPABASE_URL="",
    OTP_HMAC_SECRET=TEST_OTP_SECRET,
)
class Dev4QuickMenuAndHandoverAPITests(APITestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with connection.cursor() as cursor:
            for ddl in _build_dev4_ddl(connection.vendor == "postgresql"):
                cursor.execute(ddl)

    def setUp(self) -> None:
        now = datetime.now(tz=UTC)
        self.tenant = PublicTenant.objects.create(
            id=uuid4(), name="Uni One", slug="uni-one", is_active=True
        )
        self.canteen = PublicCanteen.objects.create(
            id=uuid4(), tenant_id=self.tenant.id, name="Main Canteen", is_active=True
        )
        self.other_canteen = PublicCanteen.objects.create(
            id=uuid4(), tenant_id=self.tenant.id, name="North Canteen", is_active=True
        )
        self.staff_profile = PublicProfile.objects.create(
            id=uuid4(),
            name="Counter Staff",
            role="STAFF",
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            must_change_password=False,
        )
        self.admin_profile = PublicProfile.objects.create(
            id=uuid4(),
            name="Canteen Admin",
            role="CANTEEN_ADMIN",
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            must_change_password=False,
        )
        self.student_profile = PublicProfile.objects.create(
            id=uuid4(),
            name="Student",
            role="STUDENT",
            tenant_id=self.tenant.id,
            must_change_password=False,
        )
        self.menu_item = PublicQuickMenuItem.objects.create(
            id=uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            name="Veg Biryani",
            is_special=False,
            is_sold_out=False,
        )
        self.order = PublicHandoverOrder.objects.create(
            id=uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            user_id=self.student_profile.id,
            status="READY",
            created_at=now,
        )
        self.otp_code = "391042"
        salt = "abc987"
        digest = compute_otp_digest(
            TEST_OTP_SECRET, salt=salt, order_id=self.order.id, otp_code=self.otp_code
        )
        self.challenge = PublicOrderOtpChallenge.objects.create(
            id=uuid4(),
            order_id=self.order.id,
            user_id=self.student_profile.id,
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            otp_hash=f"{salt}${digest}",
            status="ACTIVE",
            attempts=0,
            max_attempts=5,
            expires_at=now + timedelta(minutes=5),
            resend_available_at=now + timedelta(seconds=60),
        )

    def _auth_header(self, user_id) -> dict[str, str]:
        return {"HTTP_AUTHORIZATION": f"Bearer {_make_supabase_jwt(user_id)}"}

    def test_quick_menu_endpoints(self) -> None:
        future_expiry = (datetime.now(tz=UTC) + timedelta(hours=4)).isoformat()
        res = self.client.patch(
            f"/api/v1/canteens/items/{self.menu_item.id}/special",
            {
                "is_special": True,
                "special_tag": "Chef's Choice",
                "special_expires_at": future_expiry,
            },
            format="json",
            **self._auth_header(self.staff_profile.id),
        )
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.menu_item.refresh_from_db()
        self.assertTrue(self.menu_item.is_special)
        self.assertEqual(self.menu_item.special_tag, "Chef's Choice")

        toggle_res = self.client.patch(
            f"/api/v1/canteens/items/{self.menu_item.id}/sold-out",
            {},
            format="json",
            **self._auth_header(self.staff_profile.id),
        )
        self.assertEqual(toggle_res.status_code, status.HTTP_200_OK)
        self.assertTrue(toggle_res.json()["is_sold_out"])

        other_staff = PublicProfile.objects.create(
            id=uuid4(),
            name="Other Staff",
            role="STAFF",
            tenant_id=self.tenant.id,
            canteen_id=self.other_canteen.id,
            must_change_password=False,
        )
        forbidden = self.client.patch(
            f"/api/v1/canteens/items/{self.menu_item.id}/sold-out",
            {},
            format="json",
            **self._auth_header(other_staff.id),
        )
        self.assertEqual(forbidden.status_code, status.HTTP_403_FORBIDDEN)

    def test_verify_pickup_lockout_admin_reset_and_success(self) -> None:
        for expected_rem in (4, 3, 2, 1):
            bad = self.client.post(
                "/api/v1/orders/verify-pickup",
                {"order_id": str(self.order.id), "otp_code": "000000"},
                format="json",
                **self._auth_header(self.staff_profile.id),
            )
            self.assertEqual(bad.status_code, 422)
            self.assertEqual(bad.json()["attempts_remaining"], expected_rem)

        locked = self.client.post(
            "/api/v1/orders/verify-pickup",
            {"order_id": str(self.order.id), "otp_code": "000000"},
            format="json",
            **self._auth_header(self.staff_profile.id),
        )
        self.assertEqual(locked.status_code, 423)
        self.challenge.refresh_from_db()
        self.assertEqual(self.challenge.status, "LOCKED")
        self.assertEqual(self.challenge.attempts, 5)

        staff_reset = self.client.post(
            f"/api/v1/orders/{self.order.id}/reset-otp",
            {},
            format="json",
            **self._auth_header(self.staff_profile.id),
        )
        self.assertEqual(staff_reset.status_code, status.HTTP_403_FORBIDDEN)

        admin_reset = self.client.post(
            f"/api/v1/orders/{self.order.id}/reset-otp",
            {},
            format="json",
            **self._auth_header(self.admin_profile.id),
        )
        self.assertEqual(admin_reset.status_code, status.HTTP_200_OK)
        self.assertEqual(admin_reset.json()["attempts"], 0)
        self.assertEqual(admin_reset.json()["status"], "ACTIVE")

        ok = self.client.post(
            "/api/v1/orders/verify-pickup",
            {"order_id": str(self.order.id), "otp_code": self.otp_code},
            format="json",
            **self._auth_header(self.staff_profile.id),
        )
        self.assertEqual(ok.status_code, status.HTTP_200_OK)
        self.assertEqual(ok.json()["status"], "COLLECTED")
        self.assertTrue(
            PublicOrderSecurityAuditLog.objects.filter(
                order_id=self.order.id, action_type="VERIFICATION_SUCCESS"
            ).exists()
        )

    def test_verify_pickup_otp_only_preview_then_confirm_collection(self) -> None:
        preview = self.client.post(
            "/api/v1/orders/verify-pickup",
            {"otp_code": self.otp_code, "preview_only": True},
            format="json",
            **self._auth_header(self.staff_profile.id),
        )
        self.assertEqual(preview.status_code, status.HTTP_200_OK)
        body = preview.json()
        self.assertEqual(body["order_id"], str(self.order.id))
        self.assertEqual(body["status"], "READY")
        self.assertIsNone(body["collected_at"])
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "READY")

        # Cross-canteen isolation: OTP from canteen A does not resolve for canteen B staff
        other_staff = PublicProfile.objects.create(
            id=uuid4(),
            name="Other Canteen Staff",
            role="STAFF",
            tenant_id=self.tenant.id,
            canteen_id=self.other_canteen.id,
            must_change_password=False,
        )
        foreign_try = self.client.post(
            "/api/v1/orders/verify-pickup",
            {"otp_code": self.otp_code, "preview_only": True},
            format="json",
            **self._auth_header(other_staff.id),
        )
        self.assertEqual(foreign_try.status_code, 422)

        confirm = self.client.post(
            "/api/v1/orders/verify-pickup",
            {
                "order_id": body["order_id"],
                "otp_code": self.otp_code,
                "preview_only": False,
            },
            format="json",
            **self._auth_header(self.staff_profile.id),
        )
        self.assertEqual(confirm.status_code, status.HTTP_200_OK)
        self.assertEqual(confirm.json()["status"], "COLLECTED")
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "COLLECTED")

    def test_manual_collection_override_endpoint(self) -> None:
        bad = self.client.post(
            f"/api/v1/orders/{self.order.id}/override-collection",
            {"reason": "no"},
            format="json",
            **self._auth_header(self.staff_profile.id),
        )
        self.assertEqual(bad.status_code, status.HTTP_400_BAD_REQUEST)

        ok = self.client.post(
            f"/api/v1/orders/{self.order.id}/override-collection",
            {"reason": "Student phone died at counter"},
            format="json",
            **self._auth_header(self.staff_profile.id),
        )
        self.assertEqual(ok.status_code, status.HTTP_200_OK)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "COLLECTED")
        self.assertEqual(
            PublicOrderCollectionOverride.objects.filter(
                order_id=self.order.id
            ).count(),
            1,
        )
