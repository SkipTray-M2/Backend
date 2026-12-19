"""Tests for Staff / Kitchen Staff Website BE 1 tasks: STF-04 and STF-05."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta

from django.core.cache import cache
from django.db import connection
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from domain.orders.otp_verifier import compute_otp_digest
from infrastructure.persistence.models import (
    PublicCanteen,
    PublicMenuItem,
    PublicOrder,
    PublicOrderItem,
    PublicOrderOtpChallenge,
    PublicOrderSecurityAuditLog,
    PublicProfile,
    PublicTenant,
    PublicTenantSettings,
)
from interface.v1.tests import (
    TEST_JWT_SECRET,
    _build_ddl_statements,
    _make_supabase_jwt,
)

_TEST_OTP_SECRET = "test-only-staff-handover-otp-secret!"


@override_settings(
    SUPABASE_JWT_SECRET=TEST_JWT_SECRET,
    SUPABASE_URL="",
    OTP_HMAC_SECRET=_TEST_OTP_SECRET,
    SECURE_SSL_REDIRECT=False,
)
class StaffCounterHandoverBE1Tests(APITestCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        is_postgres = connection.vendor == "postgresql"
        uuid_type = "UUID" if is_postgres else "TEXT"
        dt_type = "TIMESTAMPTZ" if is_postgres else "TEXT"
        json_type = "JSONB" if is_postgres else "TEXT"
        json_default = "'[]'::jsonb" if is_postgres else "'[]'"
        gst_type = "NUMERIC(5,2)" if is_postgres else "REAL"
        with connection.cursor() as cursor:
            for ddl in _build_ddl_statements(is_postgres):
                cursor.execute(ddl)
            cursor.execute(
                f"""
                CREATE TABLE IF NOT EXISTS payment_intents (
                    id {uuid_type} PRIMARY KEY,
                    tenant_id {uuid_type} NOT NULL,
                    canteen_id {uuid_type} NOT NULL,
                    user_id {uuid_type} NOT NULL,
                    idempotency_key VARCHAR(128) NOT NULL,
                    request_hash VARCHAR(128) NOT NULL,
                    cart_snapshot {json_type} NOT NULL DEFAULT {json_default},
                    pickup_slot {dt_type} NOT NULL,
                    subtotal_paise INTEGER NOT NULL DEFAULT 0,
                    gst_rate_percent {gst_type} NOT NULL DEFAULT 0.00,
                    gst_amount_paise INTEGER NOT NULL DEFAULT 0,
                    amount_paise INTEGER NOT NULL,
                    is_tax_inclusive BOOLEAN NOT NULL DEFAULT TRUE,
                    currency VARCHAR(8) NOT NULL DEFAULT 'INR',
                    provider VARCHAR(32) NOT NULL,
                    provider_order_id VARCHAR(128) UNIQUE NOT NULL,
                    payment_session_id VARCHAR(255) NOT NULL DEFAULT '',
                    upi_uri TEXT NOT NULL DEFAULT '',
                    payment_url TEXT NOT NULL DEFAULT '',
                    status VARCHAR(32) NOT NULL,
                    order_id {uuid_type} NULL,
                    transaction_reference_number TEXT NULL,
                    expires_at {dt_type} NOT NULL,
                    created_at {dt_type} NOT NULL
                )
                """
            )
            cursor.execute(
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
                """
            )

    @classmethod
    def tearDownClass(cls) -> None:
        is_postgres = connection.vendor == "postgresql"
        cascade = " CASCADE" if is_postgres else ""
        with connection.cursor() as cursor:
            if is_postgres:
                cursor.execute("DROP TABLE IF EXISTS auth.users CASCADE")
            for table in (
                "order_delay_logs",
                "order_security_audit_log",
                "order_collection_overrides",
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
                "payment_intents",
                "canteens",
                "profiles",
                "tenant_settings",
                "tenants",
            ):
                cursor.execute(f"DROP TABLE IF EXISTS {table}{cascade}")
        super().tearDownClass()

    def setUp(self) -> None:
        cache.clear()
        self.tenant = PublicTenant.objects.create(
            id=uuid.uuid4(),
            name="Vistas Campus",
            slug="vistas-campus",
            is_active=True,
        )
        PublicTenantSettings.objects.create(
            id=uuid.uuid4(),
            tenant=self.tenant,
            display_name="Vistas Campus",
        )
        self.canteen = PublicCanteen.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            name="Main Canteen",
            is_active=True,
        )
        self.other_canteen = PublicCanteen.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            name="North Canteen",
            is_active=True,
        )

        self.staff_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=self.staff_id,
            name="Kitchen Staff",
            role="STAFF",
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            must_change_password=False,
        )
        self.other_staff_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=self.other_staff_id,
            name="North Staff",
            role="STAFF",
            tenant_id=self.tenant.id,
            canteen_id=self.other_canteen.id,
            must_change_password=False,
        )
        self.student_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=self.student_id,
            name="Arjun Student",
            role="STUDENT",
            tenant_id=self.tenant.id,
            must_change_password=False,
        )

        self.item_dosa = PublicMenuItem.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            name="Masala Dosa",
            veg_non_veg="VEG",
            price="65.00",
            category="Breakfast",
        )
        self.item_coffee = PublicMenuItem.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            name="Filter Coffee",
            veg_non_veg="VEG",
            price="25.00",
            category="Beverages",
        )

    def _auth(self, user_id: uuid.UUID, email: str) -> dict[str, str]:
        return {"HTTP_AUTHORIZATION": f"Bearer {_make_supabase_jwt(user_id, email)}"}

    def _create_ready_order_with_intent(
        self,
        *,
        order_payment_status: str = "PENDING",
        intent_status: str = "PAID",
        tx_ref: str = "UTR_STF_001",
    ) -> PublicOrder:
        now = datetime.now(UTC)
        intent_id = uuid.uuid4()
        order = PublicOrder.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            user_id=self.student_id,
            payment_intent_id=intent_id,
            payment_status=order_payment_status,
            status="READY",
            order_number=42,
            pickup_time="12:30",
            is_takeaway=True,
            created_at=now,
        )
        PublicOrderItem.objects.create(
            id=uuid.uuid4(),
            order_id=order.id,
            menu_item_id=self.item_dosa.id,
            quantity=2,
            unit_price="65.00",
        )
        PublicOrderItem.objects.create(
            id=uuid.uuid4(),
            order_id=order.id,
            menu_item_id=self.item_coffee.id,
            quantity=1,
            unit_price="25.00",
        )

        is_sqlite = connection.vendor == "sqlite"
        with connection.cursor() as cursor:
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
                    intent_id.hex if is_sqlite else str(intent_id),
                    self.tenant.id.hex if is_sqlite else str(self.tenant.id),
                    self.canteen.id.hex if is_sqlite else str(self.canteen.id),
                    self.student_id.hex if is_sqlite else str(self.student_id),
                    f"idem_{intent_id.hex}",
                    "req_hash",
                    "[]",
                    now,
                    15500,
                    "INR",
                    "ZOHO_PAY",
                    f"zoho_{intent_id.hex[:8]}",
                    intent_status,
                    order.id.hex if is_sqlite else str(order.id),
                    tx_ref,
                    now + timedelta(minutes=10),
                    now,
                ],
            )
        return order

    def test_stf04_stf05_otp_qr_preview_handover_and_replay_rejection(self) -> None:
        order = self._create_ready_order_with_intent(
            order_payment_status="PENDING",
            intent_status="PAID",
            tx_ref="UTR_STF_PREVIEW_42",
        )
        student_headers = self._auth(self.student_id, "arjun@test.edu")
        staff_headers = self._auth(self.staff_id, "staff@skip.co")

        # Student generates 6-digit OTP + QR payload for READY order
        otp_resp = self.client.post(
            f"/api/v1/orders/{order.id}/request-otp",
            {},
            format="json",
            **student_headers,
        )
        self.assertEqual(otp_resp.status_code, status.HTTP_200_OK, msg=otp_resp.data)
        otp_code = otp_resp.data["otp_code"]
        qr_payload = otp_resp.data["qr_payload"]

        # 1. STF-04: OTP-only preview returns itemized list and resolved PAID badge
        otp_preview = self.client.post(
            "/api/v1/orders/verify-pickup",
            {"otp_code": otp_code, "preview_only": True},
            format="json",
            **staff_headers,
        )
        self.assertEqual(otp_preview.status_code, status.HTTP_200_OK, msg=otp_preview.data)
        self.assertEqual(otp_preview.data["order_id"], str(order.id))
        self.assertEqual(otp_preview.data["order_number"], 42)
        self.assertEqual(otp_preview.data["status"], "READY")
        self.assertEqual(otp_preview.data["payment_status"], "PAID")
        self.assertEqual(otp_preview.data["transaction_reference_number"], "UTR_STF_PREVIEW_42")
        self.assertEqual(otp_preview.data["customer_name"], "Arjun Student")
        self.assertIsNone(otp_preview.data["collected_at"])
        self.assertIsNone(otp_preview.data["otp_used_at"])
        items_by_name = {it["item_name"]: it["quantity"] for it in otp_preview.data["items"]}
        self.assertEqual(items_by_name, {"Masala Dosa": 2, "Filter Coffee": 1})

        # 2. STF-04: QR payload preview (standard JSON, camelCase JSON, and order_id:otp)
        camel_qr = json.dumps({"orderId": str(order.id), "otpCode": otp_code})
        colon_qr = f"{order.id}:{otp_code}"
        for idx, token in enumerate((qr_payload, camel_qr, colon_qr)):
            qr_preview = self.client.post(
                "/api/v1/orders/verify-pickup",
                {"qr_token": token, "preview_only": True},
                format="json",
                **staff_headers,
            )
            self.assertEqual(qr_preview.status_code, status.HTTP_200_OK, msg=f"case {idx}: {qr_preview.data}")
            self.assertEqual(qr_preview.data["status"], "READY")
            self.assertEqual(qr_preview.data["payment_status"], "PAID")

        # 3. STF-05: Confirm handover with QR/OTP -> marks COLLECTED & VERIFIED
        confirm_resp = self.client.post(
            "/api/v1/orders/verify-pickup",
            {"qr_token": qr_payload, "preview_only": False},
            format="json",
            **staff_headers,
        )
        self.assertEqual(confirm_resp.status_code, status.HTTP_200_OK, msg=confirm_resp.data)
        self.assertEqual(confirm_resp.data["status"], "COLLECTED")
        self.assertIsNotNone(confirm_resp.data["collected_at"])
        self.assertIsNotNone(confirm_resp.data["otp_used_at"])

        order.refresh_from_db()
        self.assertEqual(order.status, "COLLECTED")
        challenge = PublicOrderOtpChallenge.objects.get(order_id=order.id)
        self.assertEqual(challenge.status, "VERIFIED")
        self.assertIsNotNone(challenge.verified_at)
        self.assertEqual(
            PublicOrderSecurityAuditLog.objects.filter(
                order_id=order.id,
                action_type="VERIFICATION_SUCCESS",
            ).count(),
            1,
        )

        # 4. STF-05: Replaying the SAME QR (confirm and preview) or SAME OTP must be rejected
        replay_qr = self.client.post(
            "/api/v1/orders/verify-pickup",
            {"qr_token": qr_payload, "preview_only": False},
            format="json",
            **staff_headers,
        )
        self.assertEqual(replay_qr.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(replay_qr.data["code"], "INVALID_ORDER_STATUS")

        replay_qr_preview = self.client.post(
            "/api/v1/orders/verify-pickup",
            {"qr_token": qr_payload, "preview_only": True},
            format="json",
            **staff_headers,
        )
        self.assertEqual(replay_qr_preview.status_code, status.HTTP_409_CONFLICT)

        replay_otp = self.client.post(
            "/api/v1/orders/verify-pickup",
            {"otp_code": otp_code, "preview_only": False},
            format="json",
            **staff_headers,
        )
        self.assertEqual(replay_otp.status_code, 422)
        self.assertEqual(replay_otp.data["code"], "INVALID_OTP")

        replay_otp_preview = self.client.post(
            "/api/v1/orders/verify-pickup",
            {"otp_code": otp_code, "preview_only": True},
            format="json",
            **staff_headers,
        )
        self.assertEqual(replay_otp_preview.status_code, 422)
        self.assertEqual(replay_otp_preview.data["code"], "INVALID_OTP")

        # Audit log still has exactly one VERIFICATION_SUCCESS
        self.assertEqual(
            PublicOrderSecurityAuditLog.objects.filter(
                order_id=order.id,
                action_type="VERIFICATION_SUCCESS",
            ).count(),
            1,
        )

        # Student cannot issue a new OTP after order collection
        reissue_resp = self.client.post(
            f"/api/v1/orders/{order.id}/request-otp",
            {},
            format="json",
            **student_headers,
        )
        self.assertEqual(reissue_resp.status_code, status.HTTP_409_CONFLICT)

    def test_stf04_qr_validation_errors_and_expired_otp_rejected(self) -> None:
        staff_headers = self._auth(self.staff_id, "staff@skip.co")

        malformed_json = self.client.post(
            "/api/v1/orders/verify-pickup",
            {"qr_token": "{not-valid-json", "preview_only": True},
            format="json",
            **staff_headers,
        )
        self.assertEqual(malformed_json.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("qr_token", malformed_json.data["details"])

        non_dict_json = self.client.post(
            "/api/v1/orders/verify-pickup",
            {"qr_token": '["unexpected"]', "preview_only": True},
            format="json",
            **staff_headers,
        )
        self.assertEqual(non_dict_json.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("qr_token", non_dict_json.data["details"])

        bad_uuid = self.client.post(
            "/api/v1/orders/verify-pickup",
            {"qr_token": "INVALID-QR-TOKEN-000", "preview_only": True},
            format="json",
            **staff_headers,
        )
        self.assertEqual(bad_uuid.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("qr_token", bad_uuid.data["details"])

        # Expired challenge must fail with 410 OTP_EXPIRED on both OTP and QR
        order = self._create_ready_order_with_intent()
        now = datetime.now(UTC)
        salt = "salt_exp"
        expired_otp = "718293"
        PublicOrderOtpChallenge.objects.create(
            id=uuid.uuid4(),
            order_id=order.id,
            user_id=self.student_id,
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            otp_hash=f"{salt}${compute_otp_digest(_TEST_OTP_SECRET, salt=salt, order_id=order.id, otp_code=expired_otp)}",
            expires_at=now - timedelta(seconds=10),
            resend_available_at=now - timedelta(minutes=4),
            status="ACTIVE",
        )
        expired_qr = json.dumps({"order_id": str(order.id), "otp": expired_otp})

        exp_otp_resp = self.client.post(
            "/api/v1/orders/verify-pickup",
            {"otp_code": expired_otp, "preview_only": True},
            format="json",
            **staff_headers,
        )
        self.assertEqual(exp_otp_resp.status_code, status.HTTP_410_GONE)
        self.assertEqual(exp_otp_resp.data["code"], "OTP_EXPIRED")

        exp_qr_resp = self.client.post(
            "/api/v1/orders/verify-pickup",
            {"qr_token": expired_qr, "preview_only": True},
            format="json",
            **staff_headers,
        )
        self.assertEqual(exp_qr_resp.status_code, status.HTTP_410_GONE)
        self.assertEqual(exp_qr_resp.data["code"], "OTP_EXPIRED")

    def test_stf04_cross_canteen_staff_and_student_blocked(self) -> None:
        order = self._create_ready_order_with_intent()
        student_headers = self._auth(self.student_id, "arjun@test.edu")
        otp_resp = self.client.post(
            f"/api/v1/orders/{order.id}/request-otp",
            {},
            format="json",
            **student_headers,
        )
        otp_code = otp_resp.data["otp_code"]
        qr_payload = otp_resp.data["qr_payload"]

        other_staff_headers = self._auth(self.other_staff_id, "north@skip.co")

        cross_qr = self.client.post(
            "/api/v1/orders/verify-pickup",
            {"qr_token": qr_payload, "preview_only": True},
            format="json",
            **other_staff_headers,
        )
        self.assertEqual(cross_qr.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(cross_qr.data["code"], "FORBIDDEN_CANTEEN_ACCESS")

        cross_otp = self.client.post(
            "/api/v1/orders/verify-pickup",
            {"otp_code": otp_code, "preview_only": True},
            format="json",
            **other_staff_headers,
        )
        self.assertEqual(cross_otp.status_code, 422)
        self.assertEqual(cross_otp.data["code"], "INVALID_OTP")

        student_try = self.client.post(
            "/api/v1/orders/verify-pickup",
            {"otp_code": otp_code, "preview_only": True},
            format="json",
            **student_headers,
        )
        self.assertEqual(student_try.status_code, status.HTTP_403_FORBIDDEN)
