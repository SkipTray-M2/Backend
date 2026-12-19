"""API & repository tests for payment_status and transaction_reference_number across order endpoints."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import uuid

from django.conf import settings
from django.db import connection
from django.test import override_settings
import jwt
from rest_framework import status
from rest_framework.test import APITestCase

from domain.orders.otp_verifier import compute_otp_digest
from infrastructure.persistence.models import (
    PublicCanteen,
    PublicLunchSlotConfig,
    PublicMenuItem,
    PublicOrder,
    PublicOrderItem,
    PublicOrderOtpChallenge,
    PublicProfile,
    PublicTenant,
    PublicTenantSettings,
)
from interface.v1.tests import TEST_JWT_SECRET

_TEST_MIDDLEWARE = [m for m in settings.MIDDLEWARE if "whitenoise" not in m.lower()]
_TEST_OTP_SECRET = "test-only-otp-hmac-secret-32-bytes!"


def _make_jwt(user_id: uuid.UUID, email: str = "user@uni.edu") -> str:
    now = datetime.now(UTC)
    payload = {
        "sub": str(user_id),
        "email": email,
        "aud": "authenticated",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(hours=1)).timestamp()),
    }
    return jwt.encode(payload, TEST_JWT_SECRET, algorithm="HS256")


def _ddl_statements(is_postgres: bool) -> list[str]:
    uuid_type = "UUID" if is_postgres else "TEXT"
    dt_type = "TIMESTAMPTZ" if is_postgres else "TEXT"
    json_type = "JSONB" if is_postgres else "TEXT"
    json_default = "'{}'::jsonb" if is_postgres else "'{}'"
    statements = [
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
        CREATE TABLE IF NOT EXISTS tenant_settings (
            id {uuid_type} PRIMARY KEY,
            tenant_id {uuid_type} NOT NULL UNIQUE,
            display_name TEXT NOT NULL,
            logo_url TEXT NOT NULL DEFAULT '',
            primary_color TEXT NOT NULL DEFAULT '#1B365D',
            timezone TEXT NOT NULL DEFAULT 'Asia/Kolkata'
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
        CREATE TABLE IF NOT EXISTS lunch_slot_configs (
            id {uuid_type} PRIMARY KEY,
            tenant_id {uuid_type} NULL,
            canteen_id {uuid_type} NOT NULL UNIQUE,
            is_lunch_enabled BOOLEAN NOT NULL DEFAULT TRUE,
            is_sunday_closed BOOLEAN NOT NULL DEFAULT FALSE,
            slot_mode TEXT NOT NULL DEFAULT 'INTERVAL',
            service_start_time TEXT NOT NULL DEFAULT '11:30',
            service_end_time TEXT NOT NULL DEFAULT '14:30',
            slot_duration_minutes INTEGER NOT NULL DEFAULT 30,
            custom_slots {json_type} NOT NULL DEFAULT '[]',
            disabled_slots {json_type} NOT NULL DEFAULT '[]',
            slot_capacities {json_type} NOT NULL DEFAULT {json_default},
            default_slot_capacity INTEGER NOT NULL DEFAULT 50,
            default_prep_time_minutes INTEGER NOT NULL DEFAULT 10,
            max_concurrent_orders INTEGER NOT NULL DEFAULT 40,
            min_notice_minutes INTEGER NOT NULL DEFAULT 15,
            order_cutoff_minutes INTEGER NOT NULL DEFAULT 5,
            kitchen_parallelism INTEGER NOT NULL DEFAULT 2,
            max_items_per_order INTEGER NOT NULL DEFAULT 5,
            created_at {dt_type} NOT NULL,
            updated_at {dt_type} NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS menu_items (
            id {uuid_type} PRIMARY KEY,
            tenant_id {uuid_type} NOT NULL,
            canteen_id {uuid_type} NOT NULL,
            name TEXT NOT NULL,
            short_description TEXT NULL,
            veg_non_veg TEXT NOT NULL DEFAULT 'VEG',
            is_sold_out BOOLEAN NOT NULL DEFAULT FALSE,
            price NUMERIC(10, 2) NOT NULL DEFAULT 50.00,
            prep_time_minutes INTEGER NOT NULL DEFAULT 10,
            category TEXT NOT NULL DEFAULT 'Meals',
            gst_rate_percent NUMERIC(5, 2) NULL,
            hsn_code TEXT NULL DEFAULT '996331',
            is_special BOOLEAN NOT NULL DEFAULT FALSE,
            special_tag TEXT NULL,
            special_expires_at {dt_type} NULL,
            inv_product_id {uuid_type} NULL,
            created_at {dt_type} NOT NULL,
            updated_at {dt_type} NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS payment_intents (
            id {uuid_type} PRIMARY KEY,
            tenant_id {uuid_type} NOT NULL,
            canteen_id {uuid_type} NOT NULL,
            user_id {uuid_type} NOT NULL,
            idempotency_key TEXT NOT NULL,
            request_hash TEXT NOT NULL,
            cart_snapshot {json_type} NOT NULL DEFAULT '[]',
            pickup_slot {dt_type} NOT NULL,
            amount_paise INTEGER NOT NULL,
            currency TEXT NOT NULL DEFAULT 'INR',
            provider TEXT NOT NULL DEFAULT 'ZOHO_PAY',
            provider_order_id TEXT NOT NULL UNIQUE,
            payment_session_id TEXT NOT NULL DEFAULT '',
            upi_uri TEXT NOT NULL DEFAULT '',
            payment_url TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'INITIATED',
            order_id {uuid_type} NULL,
            transaction_reference_number TEXT NULL,
            paid_at {dt_type} NULL,
            expires_at {dt_type} NOT NULL,
            created_at {dt_type} NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS orders (
            id {uuid_type} PRIMARY KEY,
            tenant_id {uuid_type} NOT NULL,
            canteen_id {uuid_type} NOT NULL,
            user_id {uuid_type} NOT NULL,
            payment_id {uuid_type} NULL,
            payment_intent_id {uuid_type} NULL,
            payment_status TEXT NOT NULL DEFAULT 'PENDING',
            status TEXT NOT NULL DEFAULT 'PLACED',
            order_number INTEGER NOT NULL DEFAULT 1,
            pickup_time TEXT NOT NULL DEFAULT '12:00',
            requested_pickup_time {dt_type} NULL,
            estimated_prep_duration_minutes INTEGER NOT NULL DEFAULT 12,
            planned_prep_start_time {dt_type} NULL,
            target_ready_by_time {dt_type} NULL,
            preparation_started_at {dt_type} NULL,
            accepted_at {dt_type} NULL,
            ready_at {dt_type} NULL,
            collected_at {dt_type} NULL,
            otp_used_at {dt_type} NULL,
            idempotency_key {uuid_type} NULL UNIQUE,
            is_takeaway BOOLEAN NOT NULL DEFAULT FALSE,
            is_test BOOLEAN NOT NULL DEFAULT FALSE,
            total_tax_amount NUMERIC(10, 2) NULL,
            cancellation_reason TEXT NULL,
            created_at {dt_type} NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS order_items (
            id {uuid_type} PRIMARY KEY,
            order_id {uuid_type} NOT NULL,
            menu_item_id {uuid_type} NOT NULL,
            quantity INTEGER NOT NULL,
            unit_price NUMERIC(10, 2) NULL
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
            ip_address TEXT NULL,
            metadata {json_type} NOT NULL DEFAULT {json_default},
            created_at {dt_type} NOT NULL
        )
        """,
    ]
    if is_postgres:
        statements = [
            "CREATE SCHEMA IF NOT EXISTS auth",
            "CREATE TABLE IF NOT EXISTS auth.users (id UUID PRIMARY KEY, email TEXT)",
            *statements,
        ]
    return statements


@override_settings(
    SUPABASE_JWT_SECRET=TEST_JWT_SECRET,
    OTP_HMAC_SECRET=_TEST_OTP_SECRET,
    MIDDLEWARE=_TEST_MIDDLEWARE,
)
class OrderPaymentDetailsAPITests(APITestCase):
    """Integration tests verifying payment_status and transaction_reference_number across all 4 APIs."""

    def setUp(self) -> None:
        super().setUp()
        is_postgres = connection.vendor == "postgresql"
        with connection.cursor() as cursor:
            for stmt in _ddl_statements(is_postgres):
                cursor.execute(stmt)
            for tbl in (
                "order_security_audit_log",
                "order_collection_overrides",
                "order_otp_challenges",
                "order_items",
                "orders",
                "payment_intents",
                "menu_items",
                "lunch_slot_configs",
                "canteens",
                "profiles",
                "tenant_settings",
                "tenants",
            ):
                cursor.execute(f"DELETE FROM {tbl}")

        self.tenant = PublicTenant.objects.create(
            id=uuid.uuid4(), name="Test Uni", slug="test-uni", is_active=True
        )
        PublicTenantSettings.objects.create(
            id=uuid.uuid4(), tenant=self.tenant, display_name="Test Uni"
        )
        self.other_tenant = PublicTenant.objects.create(
            id=uuid.uuid4(), name="Other Uni", slug="other-uni", is_active=True
        )
        self.canteen = PublicCanteen.objects.create(
            id=uuid.uuid4(), tenant_id=self.tenant.id, name="Main Canteen", is_active=True
        )
        self.other_canteen = PublicCanteen.objects.create(
            id=uuid.uuid4(), tenant_id=self.tenant.id, name="Other Canteen", is_active=True
        )
        PublicLunchSlotConfig.objects.create(
            id=uuid.uuid4(), tenant_id=self.tenant.id, canteen_id=self.canteen.id
        )

        self.student_id = uuid.uuid4()
        self.other_student_id = uuid.uuid4()
        self.staff_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=self.student_id,
            name="Alice Student",
            role="STUDENT",
            tenant_id=self.tenant.id,
        )
        PublicProfile.objects.create(
            id=self.other_student_id,
            name="Bob Student",
            role="STUDENT",
            tenant_id=self.tenant.id,
        )
        PublicProfile.objects.create(
            id=self.staff_id,
            name="Counter Staff",
            role="STAFF",
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
        )

        self.menu_item = PublicMenuItem.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            name="Masala Dosa",
            price="60.00",
        )

        self.student_headers = {
            "HTTP_AUTHORIZATION": f"Bearer {_make_jwt(self.student_id, 'alice@uni.edu')}",
            "HTTP_X_TENANT_SLUG": self.tenant.slug,
        }
        self.staff_headers = {
            "HTTP_AUTHORIZATION": f"Bearer {_make_jwt(self.staff_id, 'staff@uni.edu')}",
            "HTTP_X_TENANT_SLUG": self.tenant.slug,
        }

    def _create_order_with_payment(
        self,
        *,
        user_id: uuid.UUID | None = None,
        canteen_id: uuid.UUID | None = None,
        order_status: str = "PLACED",
        order_number: int = 101,
        payment_status: str = "PAID",
        tx_ref: str | None = "UTR_ZOHO_998877",
        link_via_order_col: bool = True,
        link_via_intent_order_id: bool = True,
    ) -> PublicOrder:
        now = datetime.now(UTC)
        order_id = uuid.uuid4()
        intent_id = uuid.uuid4() if tx_ref is not None or payment_status == "PAID" else None
        uid = user_id or self.student_id
        cid = canteen_id or self.canteen.id

        order = PublicOrder.objects.create(
            id=order_id,
            tenant_id=self.tenant.id,
            canteen_id=cid,
            user_id=uid,
            status=order_status,
            order_number=order_number,
            pickup_time="12:30",
            target_ready_by_time=now + timedelta(minutes=15),
        )
        PublicOrderItem.objects.create(
            id=uuid.uuid4(),
            order_id=order.id,
            menu_item_id=self.menu_item.id,
            quantity=1,
            unit_price="60.00",
        )

        is_sqlite = connection.vendor == "sqlite"
        db_oid = order.id.hex if is_sqlite else str(order.id)

        with connection.cursor() as cursor:
            if intent_id is not None:
                db_iid = intent_id.hex if is_sqlite else str(intent_id)
                db_tid = self.tenant.id.hex if is_sqlite else str(self.tenant.id)
                db_cid = cid.hex if is_sqlite else str(cid)
                db_uid = uid.hex if is_sqlite else str(uid)
                cursor.execute(
                    """
                    INSERT INTO payment_intents (
                        id, tenant_id, canteen_id, user_id, idempotency_key, request_hash,
                        cart_snapshot, pickup_slot, amount_paise, currency, provider,
                        provider_order_id, status, order_id, transaction_reference_number,
                        expires_at, created_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    [
                        db_iid,
                        db_tid,
                        db_cid,
                        db_uid,
                        f"idem_{intent_id.hex}",
                        "hash_1",
                        "[]",
                        now,
                        6000,
                        "INR",
                        "ZOHO_PAY",
                        f"zp_order_{intent_id.hex[:8]}",
                        "CONFIRMED",
                        db_oid if link_via_intent_order_id else None,
                        tx_ref,
                        now + timedelta(minutes=5),
                        now,
                    ],
                )
            cursor.execute(
                "UPDATE orders SET payment_status = %s, payment_intent_id = %s WHERE id = %s",
                [
                    payment_status,
                    (intent_id.hex if is_sqlite else str(intent_id))
                    if (intent_id is not None and link_via_order_col)
                    else None,
                    db_oid,
                ],
            )

        return order

    def test_kitchen_queue_includes_payment_fields_and_preserves_filtering_and_isolation(self) -> None:
        paid_order = self._create_order_with_payment(
            order_status="PLACED",
            order_number=101,
            payment_status="PAID",
            tx_ref="UTR_KQ_101",
        )
        pending_order = self._create_order_with_payment(
            order_status="READY",
            order_number=102,
            payment_status="PENDING",
            tx_ref=None,
        )
        # Other canteen order must not appear
        self._create_order_with_payment(
            canteen_id=self.other_canteen.id,
            order_status="PLACED",
            order_number=103,
            payment_status="PAID",
            tx_ref="UTR_OTHER_CANTEEN",
        )

        res = self.client.get("/api/v1/orders/kitchen-queue/", **self.staff_headers)
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        orders_by_id = {str(o["id"]): o for o in res.data["orders"]}
        self.assertEqual(set(orders_by_id.keys()), {str(paid_order.id), str(pending_order.id)})

        self.assertEqual(orders_by_id[str(paid_order.id)]["payment_status"], "PAID")
        self.assertEqual(
            orders_by_id[str(paid_order.id)]["transaction_reference_number"], "UTR_KQ_101"
        )
        self.assertEqual(orders_by_id[str(pending_order.id)]["payment_status"], "PENDING")
        self.assertIsNone(orders_by_id[str(pending_order.id)]["transaction_reference_number"])

        # Filtering by status still works
        filtered = self.client.get("/api/v1/orders/kitchen-queue/?status=PLACED", **self.staff_headers)
        self.assertEqual(filtered.status_code, status.HTTP_200_OK)
        self.assertEqual(len(filtered.data["orders"]), 1)
        self.assertEqual(filtered.data["orders"][0]["transaction_reference_number"], "UTR_KQ_101")

        # Student cannot access kitchen queue
        forbidden = self.client.get("/api/v1/orders/kitchen-queue/", **self.student_headers)
        self.assertEqual(forbidden.status_code, status.HTTP_403_FORBIDDEN)

    def test_counter_handover_otp_lookup_preview_and_override_include_payment_fields(self) -> None:
        order = self._create_order_with_payment(
            order_status="READY",
            order_number=201,
            payment_status="PAID",
            tx_ref="UTR_HANDOVER_201",
            link_via_order_col=False,
            link_via_intent_order_id=True,
        )
        now = datetime.now(UTC)
        salt = "test_salt_123"
        digest = compute_otp_digest(
            _TEST_OTP_SECRET,
            salt=salt,
            order_id=order.id,
            otp_code="654321",
        )
        PublicOrderOtpChallenge.objects.create(
            id=uuid.uuid4(),
            order_id=order.id,
            user_id=self.student_id,
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            otp_hash=f"{salt}${digest}",
            expires_at=now + timedelta(minutes=10),
            resend_available_at=now,
            status="ACTIVE",
        )

        # 1. OTP-only pickup lookup in preview mode
        preview_res = self.client.post(
            "/api/v1/orders/verify-pickup",
            {"otp_code": "654321", "preview_only": True},
            format="json",
            **self.staff_headers,
        )
        self.assertEqual(preview_res.status_code, status.HTTP_200_OK)
        self.assertEqual(preview_res.data["order_id"], str(order.id))
        self.assertEqual(preview_res.data["status"], "READY")
        self.assertEqual(preview_res.data["payment_status"], "PAID")
        self.assertEqual(preview_res.data["transaction_reference_number"], "UTR_HANDOVER_201")
        self.assertIsNone(preview_res.data["collected_at"])

        # 2. Confirm handover
        confirm_res = self.client.post(
            "/api/v1/orders/verify-pickup",
            {"otp_code": "654321", "preview_only": False},
            format="json",
            **self.staff_headers,
        )
        self.assertEqual(confirm_res.status_code, status.HTTP_200_OK)
        self.assertEqual(confirm_res.data["status"], "COLLECTED")
        self.assertEqual(confirm_res.data["payment_status"], "PAID")
        self.assertEqual(confirm_res.data["transaction_reference_number"], "UTR_HANDOVER_201")

        # 3. Override collection response also includes both fields
        order_override = self._create_order_with_payment(
            order_status="READY",
            order_number=202,
            payment_status="PAID",
            tx_ref="UTR_OVERRIDE_202",
        )
        override_res = self.client.post(
            f"/api/v1/orders/{order_override.id}/override-collection",
            {"reason": "Student lost phone at counter"},
            format="json",
            **self.staff_headers,
        )
        self.assertEqual(override_res.status_code, status.HTTP_200_OK)
        self.assertEqual(override_res.data["status"], "COLLECTED")
        self.assertEqual(override_res.data["payment_status"], "PAID")
        self.assertEqual(override_res.data["transaction_reference_number"], "UTR_OVERRIDE_202")

        # 4. Unauthorized student cannot call handover
        unauth = self.client.post(
            "/api/v1/orders/verify-pickup",
            {"otp_code": "654321"},
            format="json",
            **self.student_headers,
        )
        self.assertEqual(unauth.status_code, status.HTTP_403_FORBIDDEN)

    def test_consumer_active_and_history_orders_include_payment_fields_and_enforce_ownership(self) -> None:
        active_order = self._create_order_with_payment(
            user_id=self.student_id,
            order_status="PREPARING",
            order_number=301,
            payment_status="PAID",
            tx_ref="UTR_ACTIVE_301",
        )
        history_order = self._create_order_with_payment(
            user_id=self.student_id,
            order_status="COLLECTED",
            order_number=302,
            payment_status="PAID",
            tx_ref="UTR_HIST_302",
        )
        # Other student's orders must never be exposed
        self._create_order_with_payment(
            user_id=self.other_student_id,
            order_status="PLACED",
            order_number=303,
            payment_status="PAID",
            tx_ref="UTR_OTHER_USER",
        )
        self._create_order_with_payment(
            user_id=self.other_student_id,
            order_status="COLLECTED",
            order_number=304,
            payment_status="REFUNDED",
            tx_ref="UTR_OTHER_USER_HIST",
        )

        active_res = self.client.get("/api/v1/orders/active/", **self.student_headers)
        self.assertEqual(active_res.status_code, status.HTTP_200_OK)
        self.assertEqual(len(active_res.data["results"]), 1)
        self.assertEqual(str(active_res.data["results"][0]["id"]), str(active_order.id))
        self.assertEqual(active_res.data["results"][0]["payment_status"], "PAID")
        self.assertEqual(
            active_res.data["results"][0]["transaction_reference_number"], "UTR_ACTIVE_301"
        )

        history_res = self.client.get("/api/v1/orders/history/", **self.student_headers)
        self.assertEqual(history_res.status_code, status.HTTP_200_OK)
        self.assertEqual(len(history_res.data["results"]), 1)
        self.assertEqual(str(history_res.data["results"][0]["id"]), str(history_order.id))
        self.assertEqual(history_res.data["results"][0]["payment_status"], "PAID")
        self.assertEqual(
            history_res.data["results"][0]["transaction_reference_number"], "UTR_HIST_302"
        )
