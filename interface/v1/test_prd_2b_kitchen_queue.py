"""Unit and API integration tests for PRD 2B (Dev 3: Kitchen Queue, State Machine, Batch Prep, Delay Broadcast)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone as dt_timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch
import uuid

from django.db import connection
from django.test import SimpleTestCase, override_settings
import jwt
from rest_framework import status
from rest_framework.test import APITestCase

from domain.common.exceptions import (
    InvalidOrderTransitionException,
    ValidationDomainException,
)
from domain.orders.state_machine import (
    validate_admin_status_transition,
    validate_batch_prepare_inputs,
    validate_delay_broadcast,
)
from infrastructure.auth.permissions import IsStaff
from infrastructure.persistence.models import (
    PublicCanteen,
    PublicInvProduct,
    PublicInvTransaction,
    PublicLunchSlotConfig,
    PublicMenuItem,
    PublicOrder,
    PublicOrderDelayLog,
    PublicOrderItem,
    PublicOrderOtpChallenge,
    PublicProfile,
    PublicTenant,
    PublicTenantSettings,
    PublicUserDevice,
    PublicUserNotification,
)
from interface.v1.tests import TEST_JWT_SECRET, _build_ddl_statements


def _make_jwt(user_id: uuid.UUID, email: str = "admin@uni.edu") -> str:
    now = datetime.now(dt_timezone.utc)
    payload = {
        "sub": str(user_id),
        "email": email,
        "aud": "authenticated",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(hours=1)).timestamp()),
    }
    return jwt.encode(payload, TEST_JWT_SECRET, algorithm="HS256")


class _FakePushGateway:
    def __init__(self, *, fail_for_tokens: set[str] | None = None) -> None:
        self.sent: list[dict] = []
        self.fail_for_tokens = fail_for_tokens or set()

    def send_push(
        self,
        *,
        tokens: list[str],
        title: str,
        body: str,
        data: dict | None = None,
    ) -> None:
        if any(t in self.fail_for_tokens for t in tokens):
            raise RuntimeError("Simulated push failure")
        self.sent.append({"tokens": tokens, "title": title, "body": body, "data": data})


class Dev3StateMachineUnitTests(SimpleTestCase):
    def test_valid_admin_transitions(self) -> None:
        validate_admin_status_transition("PLACED", "ACCEPTED")
        validate_admin_status_transition("PLACED", "REJECTED")
        validate_admin_status_transition("ACCEPTED", "PREPARING")
        validate_admin_status_transition("PREPARING", "READY")

    def test_invalid_backward_and_skipped_transitions_raise_409(self) -> None:
        invalid_pairs = (
            ("PLACED", "PREPARING"),
            ("PLACED", "READY"),
            ("PLACED", "CANCELLED"),
            ("ACCEPTED", "ACCEPTED"),
            ("ACCEPTED", "READY"),
            ("PREPARING", "ACCEPTED"),
            ("READY", "COLLECTED"),
            ("READY", "NO_SHOW"),
            ("REJECTED", "ACCEPTED"),
            ("COLLECTED", "READY"),
        )
        for current_status, target_status in invalid_pairs:
            with self.subTest(current=current_status, target=target_status):
                with self.assertRaises(InvalidOrderTransitionException) as ctx:
                    validate_admin_status_transition(current_status, target_status)
                self.assertEqual(ctx.exception.http_status, 409)

    def test_batch_prepare_input_validation(self) -> None:
        oid1 = uuid.uuid4()
        oid2 = uuid.uuid4()
        validate_batch_prepare_inputs([oid1, oid2])

        with self.assertRaises(ValidationDomainException):
            validate_batch_prepare_inputs([])
        with self.assertRaises(ValidationDomainException):
            validate_batch_prepare_inputs([oid1, oid1])

    def test_delay_broadcast_validation(self) -> None:
        self.assertEqual(validate_delay_broadcast(15, "  Oven backlog  "), "Oven backlog")
        for bad_delay, bad_reason in (
            (0, "Valid reason"),
            (121, "Valid reason"),
            (True, "Valid reason"),
            (False, "Valid reason"),
            (10, "ab"),
            (10, "   "),
        ):
            with self.subTest(delay=bad_delay, reason=bad_reason):
                with self.assertRaises(ValidationDomainException):
                    validate_delay_broadcast(bad_delay, bad_reason)

    def test_is_staff_permission_class(self) -> None:
        perm = IsStaff()
        tid = uuid.uuid4()
        cid = uuid.uuid4()
        staff_user = SimpleNamespace(
            is_authenticated=True,
            role="STAFF",
            tenant_id=tid,
            canteen_id=cid,
            must_change_password=False,
        )
        req_ok = SimpleNamespace(user=staff_user, tenant=SimpleNamespace(id=tid))
        self.assertTrue(perm.has_permission(req_ok, SimpleNamespace(kwargs={"canteen_id": str(cid)})))
        self.assertFalse(perm.has_permission(req_ok, SimpleNamespace(kwargs={"canteen_id": str(uuid.uuid4())})))

        for role in ("CANTEEN_ADMIN", "UNI_ADMIN", "SUPER_ADMIN", "STUDENT", "TEACHER"):
            non_staff = SimpleNamespace(
                is_authenticated=True,
                role=role,
                tenant_id=tid,
                canteen_id=cid,
                must_change_password=False,
            )
            self.assertFalse(perm.has_permission(SimpleNamespace(user=non_staff, tenant=None), SimpleNamespace(kwargs={})))


@override_settings(
    SUPABASE_JWT_SECRET=TEST_JWT_SECRET,
    SUPABASE_URL="",
    OTP_HMAC_SECRET="test-otp-hmac-secret",
    SECURE_SSL_REDIRECT=False,
)
class Dev3KitchenQueueAndLifecycleAPITests(APITestCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        is_postgres = connection.vendor == "postgresql"
        with connection.cursor() as cursor:
            for stmt in _build_ddl_statements(is_postgres):
                cursor.execute(stmt)

    def setUp(self) -> None:
        self.tenant_id = uuid.uuid4()
        self.other_tenant_id = uuid.uuid4()
        self.canteen_id = uuid.uuid4()
        self.other_canteen_id = uuid.uuid4()
        self.other_tenant_canteen_id = uuid.uuid4()
        self.admin_id = uuid.uuid4()
        self.student_id = uuid.uuid4()
        self.student2_id = uuid.uuid4()

        self.tenant = PublicTenant.objects.create(
            id=self.tenant_id,
            name="Alpha University",
            slug="alpha-uni",
            is_active=True,
        )
        PublicTenantSettings.objects.create(
            id=uuid.uuid4(),
            tenant=self.tenant,
            display_name="Alpha Eats",
            primary_color="#1B365D",
            timezone="Asia/Kolkata",
        )
        self.other_tenant = PublicTenant.objects.create(
            id=self.other_tenant_id,
            name="Beta University",
            slug="beta-uni",
            is_active=True,
        )
        PublicCanteen.objects.create(
            id=self.canteen_id,
            tenant_id=self.tenant_id,
            name="North Canteen",
            is_active=True,
        )
        PublicCanteen.objects.create(
            id=self.other_canteen_id,
            tenant_id=self.tenant_id,
            name="South Canteen",
            is_active=True,
        )
        PublicCanteen.objects.create(
            id=self.other_tenant_canteen_id,
            tenant_id=self.other_tenant_id,
            name="Beta Canteen",
            is_active=True,
        )
        PublicLunchSlotConfig.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
        )
        PublicProfile.objects.create(
            id=self.admin_id,
            name="Canteen Admin",
            role="CANTEEN_ADMIN",
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            must_change_password=False,
        )
        PublicProfile.objects.create(
            id=self.student_id,
            name="Student One",
            role="STUDENT",
            tenant_id=self.tenant_id,
            must_change_password=False,
        )
        PublicProfile.objects.create(
            id=self.student2_id,
            name="Student Two",
            role="STUDENT",
            tenant_id=self.tenant_id,
            must_change_password=False,
        )
        PublicUserDevice.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            user_id=self.student_id,
            push_token="ExponentPushToken[student1]",
            platform="ANDROID",
            is_active=True,
        )
        PublicUserDevice.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            user_id=self.student2_id,
            push_token="ExponentPushToken[student2]",
            platform="IOS",
            is_active=True,
        )

        self.inv_product = PublicInvProduct.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            product_name="Dosa Batter",
            current_stock=0,
            min_stock=2,
        )
        self.menu_item = PublicMenuItem.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            name="Masala Dosa",
            price=Decimal("50.00"),
            veg_non_veg="VEG",
            category="South Indian",
            inv_product_id=self.inv_product.id,
            is_sold_out=True,
        )

        self.admin_headers = {
            "HTTP_AUTHORIZATION": f"Bearer {_make_jwt(self.admin_id)}",
            "HTTP_X_TENANT_SLUG": "alpha-uni",
        }
        self.student_headers = {
            "HTTP_AUTHORIZATION": f"Bearer {_make_jwt(self.student_id, 'student@uni.edu')}",
            "HTTP_X_TENANT_SLUG": "alpha-uni",
        }

    def _create_order(
        self,
        *,
        status_val: str = "PLACED",
        order_number: int = 1,
        pickup_time: str = "12:30",
        canteen_id: uuid.UUID | None = None,
        tenant_id: uuid.UUID | None = None,
        user_id: uuid.UUID | None = None,
        target_ready_by_time: datetime | None = None,
    ) -> PublicOrder:
        order = PublicOrder.objects.create(
            id=uuid.uuid4(),
            tenant_id=tenant_id or self.tenant_id,
            canteen_id=canteen_id or self.canteen_id,
            user_id=user_id or self.student_id,
            order_number=order_number,
            status=status_val,
            pickup_time=pickup_time,
            target_ready_by_time=target_ready_by_time,
            estimated_prep_duration_minutes=10,
        )
        PublicOrderItem.objects.create(
            id=uuid.uuid4(),
            order_id=order.id,
            menu_item_id=self.menu_item.id,
            quantity=2,
            unit_price=Decimal("50.00"),
        )
        return order

    def test_kitchen_queue_isolation_metrics_and_no_otp_hash(self) -> None:
        now = datetime.now(dt_timezone.utc)
        self._create_order(status_val="PLACED", order_number=1, pickup_time="12:30", target_ready_by_time=now + timedelta(minutes=10))
        self._create_order(status_val="ACCEPTED", order_number=2, pickup_time="12:30", target_ready_by_time=now + timedelta(minutes=12))
        self._create_order(status_val="PREPARING", order_number=3, pickup_time="12:45", target_ready_by_time=now + timedelta(minutes=15))
        ready_order = self._create_order(status_val="READY", order_number=4, pickup_time="12:45", target_ready_by_time=None)
        self._create_order(status_val="COLLECTED", order_number=5, pickup_time="12:30")
        self._create_order(status_val="PLACED", order_number=6, canteen_id=self.other_canteen_id)
        self._create_order(status_val="PLACED", order_number=7, tenant_id=self.other_tenant_id, canteen_id=self.other_tenant_canteen_id)

        PublicOrderOtpChallenge.objects.create(
            id=uuid.uuid4(),
            order_id=ready_order.id,
            user_id=self.student_id,
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            otp_hash="secret-hash-must-never-leak",
            expires_at=now + timedelta(minutes=10),
            resend_available_at=now + timedelta(minutes=1),
        )

        r_all = self.client.get("/api/v1/orders/kitchen-queue", **self.admin_headers)
        self.assertEqual(r_all.status_code, status.HTTP_200_OK)
        self.assertEqual(r_all.data["metrics"]["active_orders"], 4)
        self.assertEqual(r_all.data["metrics"]["by_status"], {"PLACED": 1, "ACCEPTED": 1, "PREPARING": 1, "READY": 1})
        self.assertEqual(len(r_all.data["orders"]), 4)
        self.assertNotIn("secret-hash-must-never-leak", str(r_all.data))
        self.assertNotIn("otp_hash", str(r_all.data))
        for card in r_all.data["orders"]:
            self.assertNotIn("tenant_id", card)
            self.assertNotIn("canteen_id", card)
            self.assertNotIn("user_id", card)

        # Filtered view preserves unfiltered metrics
        r_filtered = self.client.get("/api/v1/orders/kitchen-queue?status=PLACED", **self.admin_headers)
        self.assertEqual(r_filtered.status_code, status.HTTP_200_OK)
        self.assertEqual(r_filtered.data["metrics"]["active_orders"], 4)
        self.assertEqual(len(r_filtered.data["orders"]), 1)
        self.assertEqual(r_filtered.data["orders"][0]["status"], "PLACED")

        # Student cannot access kitchen queue
        r_forbidden = self.client.get("/api/v1/orders/kitchen-queue", **self.student_headers)
        self.assertEqual(r_forbidden.status_code, status.HTTP_403_FORBIDDEN)

    def test_transition_order_status_lifecycle_and_rejection_restoration(self) -> None:
        fake_push = _FakePushGateway()
        order = self._create_order(status_val="PLACED", order_number=10)

        with patch("interface.v1.container.ExpoPushAdapter", return_value=fake_push):
            r_acc = self.client.patch(f"/api/v1/orders/{order.id}/status", {"status": "ACCEPTED"}, format="json", **self.admin_headers)
            self.assertEqual(r_acc.status_code, status.HTTP_200_OK)
            self.assertEqual(r_acc.data["status"], "ACCEPTED")
            self.assertIsNotNone(r_acc.data["accepted_at"])

            r_prep = self.client.patch(f"/api/v1/orders/{order.id}/status", {"status": "PREPARING"}, format="json", **self.admin_headers)
            self.assertEqual(r_prep.status_code, status.HTTP_200_OK)
            self.assertIsNotNone(r_prep.data["preparation_started_at"])

            r_ready = self.client.patch(f"/api/v1/orders/{order.id}/status", {"status": "READY"}, format="json", **self.admin_headers)
            self.assertEqual(r_ready.status_code, status.HTTP_200_OK)
            self.assertIsNotNone(r_ready.data["ready_at"])

            r_bad = self.client.patch(f"/api/v1/orders/{order.id}/status", {"status": "ACCEPTED"}, format="json", **self.admin_headers)
            self.assertEqual(r_bad.status_code, status.HTTP_409_CONFLICT)

        self.assertEqual(len(fake_push.sent), 3)

        # Rejection restores stock, attributes ledger to admin_id, clears sold-out, and blocks double-reject
        rej_order = self._create_order(status_val="PLACED", order_number=11)
        with patch("interface.v1.container.ExpoPushAdapter", return_value=fake_push):
            r_rej = self.client.patch(
                f"/api/v1/orders/{rej_order.id}/status",
                {"status": "REJECTED", "cancellation_reason": "Kitchen closed early"},
                format="json",
                **self.admin_headers,
            )
            self.assertEqual(r_rej.status_code, status.HTTP_200_OK)
            self.assertEqual(r_rej.data["status"], "REJECTED")

            r_rej2 = self.client.patch(
                f"/api/v1/orders/{rej_order.id}/status",
                {"status": "REJECTED", "cancellation_reason": "Duplicate"},
                format="json",
                **self.admin_headers,
            )
            self.assertEqual(r_rej2.status_code, status.HTTP_409_CONFLICT)

        self.inv_product.refresh_from_db()
        self.menu_item.refresh_from_db()
        self.assertEqual(self.inv_product.current_stock, 2)
        self.assertFalse(self.menu_item.is_sold_out)
        tx = PublicInvTransaction.objects.get(product_id=self.inv_product.id)
        self.assertEqual(tx.transaction_type, "ADJUSTMENT")
        self.assertEqual(tx.quantity, 2)
        self.assertEqual(tx.created_by, self.admin_id)

        # Rejection rollback when linked inventory product is missing
        missing_prod_order = self._create_order(status_val="PLACED", order_number=12)
        self.inv_product.delete()
        r_missing = self.client.patch(
            f"/api/v1/orders/{missing_prod_order.id}/status",
            {"status": "REJECTED", "cancellation_reason": "Missing product"},
            format="json",
            **self.admin_headers,
        )
        self.assertEqual(r_missing.status_code, status.HTTP_404_NOT_FOUND)
        missing_prod_order.refresh_from_db()
        self.assertEqual(missing_prod_order.status, "PLACED")

    def test_batch_prepare_all_or_nothing_and_notifications(self) -> None:
        fake_push = _FakePushGateway()
        o1 = self._create_order(status_val="ACCEPTED", order_number=20, user_id=self.student_id)
        o2 = self._create_order(status_val="ACCEPTED", order_number=21, user_id=self.student2_id)
        o_placed = self._create_order(status_val="PLACED", order_number=22)

        with patch("interface.v1.container.ExpoPushAdapter", return_value=fake_push):
            # Duplicate IDs -> 400
            r_dup = self.client.post("/api/v1/orders/batch-prepare", {"order_ids": [str(o1.id), str(o1.id)]}, format="json", **self.admin_headers)
            self.assertEqual(r_dup.status_code, status.HTTP_400_BAD_REQUEST)

            # One PLACED order in batch -> 409 and rollback (o1 stays ACCEPTED, 0 pushes)
            r_fail = self.client.post("/api/v1/orders/batch-prepare", {"order_ids": [str(o1.id), str(o_placed.id)]}, format="json", **self.admin_headers)
            self.assertEqual(r_fail.status_code, status.HTTP_409_CONFLICT)
            o1.refresh_from_db()
            self.assertEqual(o1.status, "ACCEPTED")
            self.assertEqual(len(fake_push.sent), 0)

            # Valid batch -> all PREPARING, both notified
            r_ok = self.client.post("/api/v1/orders/batch-prepare", {"order_ids": [str(o2.id), str(o1.id)]}, format="json", **self.admin_headers)
            self.assertEqual(r_ok.status_code, status.HTTP_200_OK)
            self.assertEqual(r_ok.data["updated_count"], 2)

        o1.refresh_from_db()
        o2.refresh_from_db()
        self.assertEqual(o1.status, "PREPARING")
        self.assertEqual(o2.status, "PREPARING")
        self.assertIsNotNone(o1.preparation_started_at)
        self.assertEqual(len(fake_push.sent), 2)

    def test_broadcast_delay_slot_filtering_rollback_and_audit(self) -> None:
        base_time = datetime(2026, 12, 3, 12, 30, tzinfo=dt_timezone.utc)
        o_acc = self._create_order(status_val="ACCEPTED", order_number=30, pickup_time="12:30", user_id=self.student_id, target_ready_by_time=base_time)
        o_prep = self._create_order(status_val="PREPARING", order_number=31, pickup_time="12:30", user_id=self.student2_id, target_ready_by_time=base_time)
        o_placed = self._create_order(status_val="PLACED", order_number=32, pickup_time="12:30", target_ready_by_time=base_time)
        o_other_slot = self._create_order(status_val="ACCEPTED", order_number=33, pickup_time="13:00", target_ready_by_time=base_time)

        fake_push = _FakePushGateway()
        with patch("interface.v1.container.ExpoPushAdapter", return_value=fake_push):
            r_ok = self.client.post(
                "/api/v1/orders/broadcast-delay",
                {"slot_label": "12:30", "delay_minutes": 15, "reason": "Heavy lunch rush"},
                format="json",
                **self.admin_headers,
            )
        self.assertEqual(r_ok.status_code, status.HTTP_200_OK)
        self.assertEqual(r_ok.data["affected_orders_count"], 2)

        o_acc.refresh_from_db()
        o_prep.refresh_from_db()
        o_placed.refresh_from_db()
        o_other_slot.refresh_from_db()
        self.assertEqual(o_acc.target_ready_by_time, base_time + timedelta(minutes=15))
        self.assertEqual(o_prep.target_ready_by_time, base_time + timedelta(minutes=15))
        self.assertEqual(o_placed.target_ready_by_time, base_time)
        self.assertEqual(o_other_slot.target_ready_by_time, base_time)
        self.assertEqual(PublicOrderDelayLog.objects.count(), 1)
        log = PublicOrderDelayLog.objects.first()
        self.assertEqual(log.broadcast_by, self.admin_id)
        self.assertEqual(log.affected_orders_count, 2)
        self.assertEqual(PublicUserNotification.objects.filter(status="DELAY_ALERT").count(), 2)
        self.assertEqual(len(fake_push.sent), 2)

        # Missing target_ready_by_time causes rollback of both timestamps and audit log
        self._create_order(status_val="ACCEPTED", order_number=34, pickup_time="12:30", target_ready_by_time=None)
        with patch("interface.v1.container.ExpoPushAdapter", return_value=_FakePushGateway()):
            r_null = self.client.post(
                "/api/v1/orders/broadcast-delay",
                {"slot_label": "12:30", "delay_minutes": 10, "reason": "Another delay"},
                format="json",
                **self.admin_headers,
            )
        self.assertEqual(r_null.status_code, status.HTTP_409_CONFLICT)
        o_acc.refresh_from_db()
        self.assertEqual(o_acc.target_ready_by_time, base_time + timedelta(minutes=15))
        self.assertEqual(PublicOrderDelayLog.objects.count(), 1)

    def test_broadcast_delay_notification_failure_isolation(self) -> None:
        base_time = datetime(2026, 12, 3, 12, 30, tzinfo=dt_timezone.utc)
        self._create_order(
            status_val="ACCEPTED",
            order_number=40,
            pickup_time="12:30",
            user_id=self.student_id,
            target_ready_by_time=base_time,
        )
        self._create_order(
            status_val="PREPARING",
            order_number=41,
            pickup_time="12:30",
            user_id=self.student2_id,
            target_ready_by_time=base_time,
        )

        fake_push = _FakePushGateway(fail_for_tokens={"ExponentPushToken[student1]"})
        with patch("interface.v1.container.ExpoPushAdapter", return_value=fake_push):
            r_ok = self.client.post(
                "/api/v1/orders/broadcast-delay",
                {"slot_label": "12:30", "delay_minutes": 10, "reason": "Steam line maintenance"},
                format="json",
                **self.admin_headers,
            )

        self.assertEqual(r_ok.status_code, status.HTTP_200_OK)
        self.assertEqual(r_ok.data["affected_orders_count"], 2)
        self.assertEqual(PublicUserNotification.objects.filter(status="DELAY_ALERT").count(), 2)
        self.assertEqual(len(fake_push.sent), 1)
        self.assertEqual(fake_push.sent[0]["tokens"], ["ExponentPushToken[student2]"])

    def test_http_negative_cases_for_status_batch_and_delay(self) -> None:
        placed_order = self._create_order(status_val="PLACED", order_number=50)
        other_canteen_order = self._create_order(
            status_val="PLACED",
            order_number=51,
            canteen_id=self.other_canteen_id,
        )
        accepted_order = self._create_order(status_val="ACCEPTED", order_number=52)
        other_canteen_accepted = self._create_order(
            status_val="ACCEPTED",
            order_number=53,
            canteen_id=self.other_canteen_id,
        )

        r_blank_reason = self.client.patch(
            f"/api/v1/orders/{placed_order.id}/status",
            {"status": "REJECTED", "cancellation_reason": "   "},
            format="json",
            **self.admin_headers,
        )
        self.assertEqual(r_blank_reason.status_code, status.HTTP_400_BAD_REQUEST)

        r_other_canteen = self.client.patch(
            f"/api/v1/orders/{other_canteen_order.id}/status",
            {"status": "ACCEPTED"},
            format="json",
            **self.admin_headers,
        )
        self.assertEqual(r_other_canteen.status_code, status.HTTP_403_FORBIDDEN)

        r_batch_missing = self.client.post(
            "/api/v1/orders/batch-prepare",
            {"order_ids": [str(accepted_order.id), str(uuid.uuid4())]},
            format="json",
            **self.admin_headers,
        )
        self.assertEqual(r_batch_missing.status_code, status.HTTP_404_NOT_FOUND)
        accepted_order.refresh_from_db()
        self.assertEqual(accepted_order.status, "ACCEPTED")

        r_batch_forbidden = self.client.post(
            "/api/v1/orders/batch-prepare",
            {"order_ids": [str(accepted_order.id), str(other_canteen_accepted.id)]},
            format="json",
            **self.admin_headers,
        )
        self.assertEqual(r_batch_forbidden.status_code, status.HTTP_403_FORBIDDEN)
        accepted_order.refresh_from_db()
        self.assertEqual(accepted_order.status, "ACCEPTED")

        r_bool_delay = self.client.post(
            "/api/v1/orders/broadcast-delay",
            {"slot_label": "12:30", "delay_minutes": True, "reason": "Valid reason"},
            format="json",
            **self.admin_headers,
        )
        self.assertEqual(r_bool_delay.status_code, status.HTTP_400_BAD_REQUEST)

    def test_staff_kitchen_endpoints_own_canteen_200_and_cross_canteen_403(self) -> None:
        staff_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=staff_id,
            name="Kitchen Staff",
            role="STAFF",
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            must_change_password=False,
        )
        staff_headers = {
            "HTTP_AUTHORIZATION": f"Bearer {_make_jwt(staff_id, 'staff@uni.edu')}",
            "HTTP_X_TENANT_SLUG": "alpha-uni",
        }

        base_time = datetime(2026, 12, 3, 12, 30, tzinfo=dt_timezone.utc)
        own_placed = self._create_order(
            status_val="PLACED",
            order_number=60,
            pickup_time="12:30",
            target_ready_by_time=base_time,
        )
        own_accepted = self._create_order(
            status_val="ACCEPTED",
            order_number=61,
            pickup_time="12:30",
            target_ready_by_time=base_time,
        )
        other_placed = self._create_order(
            status_val="PLACED",
            order_number=62,
            canteen_id=self.other_canteen_id,
            target_ready_by_time=base_time,
        )
        other_accepted = self._create_order(
            status_val="ACCEPTED",
            order_number=63,
            canteen_id=self.other_canteen_id,
            target_ready_by_time=base_time,
        )

        # Own canteen kitchen queue -> 200 OK
        r_queue = self.client.get("/api/v1/orders/kitchen-queue", **staff_headers)
        self.assertEqual(r_queue.status_code, status.HTTP_200_OK)
        self.assertEqual(len(r_queue.data["orders"]), 2)

        with patch("interface.v1.container.ExpoPushAdapter", return_value=_FakePushGateway()):
            # Own canteen status transition -> 200 OK
            r_status = self.client.patch(
                f"/api/v1/orders/{own_placed.id}/status",
                {"status": "ACCEPTED"},
                format="json",
                **staff_headers,
            )
            self.assertEqual(r_status.status_code, status.HTTP_200_OK)

            # Own canteen batch-prepare -> 200 OK
            r_batch = self.client.post(
                "/api/v1/orders/batch-prepare",
                {"order_ids": [str(own_placed.id), str(own_accepted.id)]},
                format="json",
                **staff_headers,
            )
            self.assertEqual(r_batch.status_code, status.HTTP_200_OK)
            self.assertEqual(r_batch.data["updated_count"], 2)

            # Own canteen broadcast-delay -> 200 OK
            r_delay = self.client.post(
                "/api/v1/orders/broadcast-delay",
                {"slot_label": "12:30", "delay_minutes": 10, "reason": "Staff shift rush"},
                format="json",
                **staff_headers,
            )
            self.assertEqual(r_delay.status_code, status.HTTP_200_OK)
            self.assertEqual(r_delay.data["affected_orders_count"], 2)

        # Other canteen orders -> 403 Forbidden
        r_cross_status = self.client.patch(
            f"/api/v1/orders/{other_placed.id}/status",
            {"status": "ACCEPTED"},
            format="json",
            **staff_headers,
        )
        self.assertEqual(r_cross_status.status_code, status.HTTP_403_FORBIDDEN)

        r_cross_batch = self.client.post(
            "/api/v1/orders/batch-prepare",
            {"order_ids": [str(other_accepted.id)]},
            format="json",
            **staff_headers,
        )
        self.assertEqual(r_cross_batch.status_code, status.HTTP_403_FORBIDDEN)
