"""Tests for Canteen Admin (Mobile) BE 1 tasks: CAM-04 and CAM-07."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta

from django.conf import settings
from django.core.cache import cache
from django.db import connection
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from domain.orders.otp_verifier import compute_otp_digest
from infrastructure.persistence.models import (
    PublicCanteen,
    PublicItemReview,
    PublicMenuItem,
    PublicOrder,
    PublicOrderItem,
    PublicOrderOtpChallenge,
    PublicProfile,
    PublicTenant,
    PublicTenantSettings,
)
from interface.v1.tests import (
    TEST_JWT_SECRET,
    _build_ddl_statements,
    _make_supabase_jwt,
)

_TEST_OTP_SECRET = "test-only-cam-handover-otp-secret!"


@override_settings(
    SUPABASE_JWT_SECRET=TEST_JWT_SECRET,
    SUPABASE_URL="",
    OTP_HMAC_SECRET=_TEST_OTP_SECRET,
    SECURE_SSL_REDIRECT=False,
)
class CanteenAdminMobileBE1Tests(APITestCase):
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
        self.now = datetime.now(UTC)
        self.tenant = PublicTenant.objects.create(
            id=uuid.uuid4(),
            name="Mobile Uni",
            slug="mobile-uni",
            is_active=True,
        )
        PublicTenantSettings.objects.create(
            id=uuid.uuid4(),
            tenant=self.tenant,
            display_name="Mobile Uni",
        )
        self.canteen_a = PublicCanteen.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            name="Canteen A",
            code="CA",
            is_active=True,
        )
        self.canteen_b = PublicCanteen.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            name="Canteen B",
            code="CB",
            is_active=True,
        )

        self.admin_a_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=self.admin_a_id,
            name="Canteen A Admin",
            role="CANTEEN_ADMIN",
            tenant_id=self.tenant.id,
            canteen_id=self.canteen_a.id,
            must_change_password=False,
        )
        self.admin_b_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=self.admin_b_id,
            name="Canteen B Admin",
            role="CANTEEN_ADMIN",
            tenant_id=self.tenant.id,
            canteen_id=self.canteen_b.id,
            must_change_password=False,
        )
        self.uni_admin_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=self.uni_admin_id,
            name="Uni Admin",
            role="UNI_ADMIN",
            tenant_id=self.tenant.id,
            must_change_password=False,
        )
        self.staff_a_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=self.staff_a_id,
            name="Staff A",
            role="STAFF",
            tenant_id=self.tenant.id,
            canteen_id=self.canteen_a.id,
            must_change_password=False,
        )
        self.staff_b_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=self.staff_b_id,
            name="Staff B",
            role="STAFF",
            tenant_id=self.tenant.id,
            canteen_id=self.canteen_b.id,
            must_change_password=False,
        )
        self.student_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=self.student_id,
            name="Mobile Student",
            role="STUDENT",
            tenant_id=self.tenant.id,
            must_change_password=False,
        )

        self.item_a = PublicMenuItem.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen_a.id,
            name="Idli Sambar",
            veg_non_veg="VEG",
            price="40.00",
            category="Breakfast",
        )
        self.item_b = PublicMenuItem.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen_b.id,
            name="Secret Canteen B Thali",
            veg_non_veg="VEG",
            price="120.00",
            category="Meals",
        )

    def _auth(self, user_id: uuid.UUID, email: str) -> dict[str, str]:
        return {"HTTP_AUTHORIZATION": f"Bearer {_make_supabase_jwt(user_id, email)}"}

    def _seed_order_with_intent(
        self,
        *,
        canteen_id: uuid.UUID,
        menu_item_id: uuid.UUID,
        order_status: str,
        order_number: int,
        tx_ref: str,
        otp_code: str | None = None,
    ) -> tuple[PublicOrder, uuid.UUID]:
        intent_id = uuid.uuid4()
        order = PublicOrder.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=canteen_id,
            user_id=self.student_id,
            payment_intent_id=intent_id,
            payment_status="PAID",
            status=order_status,
            order_number=order_number,
            pickup_time="12:30",
            target_ready_by_time=self.now - timedelta(minutes=30),
            is_takeaway=False,
            created_at=self.now,
        )
        PublicOrderItem.objects.create(
            id=uuid.uuid4(),
            order_id=order.id,
            menu_item_id=menu_item_id,
            quantity=1,
            unit_price="40.00",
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
                    canteen_id.hex if is_sqlite else str(canteen_id),
                    self.student_id.hex if is_sqlite else str(self.student_id),
                    f"idem_{intent_id.hex}",
                    "req_hash",
                    "[]",
                    self.now,
                    4000,
                    "INR",
                    "ZOHO_PAY",
                    f"zoho_{intent_id.hex[:8]}",
                    "PAID",
                    order.id.hex if is_sqlite else str(order.id),
                    tx_ref,
                    self.now + timedelta(minutes=10),
                    self.now,
                ],
            )

        if otp_code is not None:
            salt = f"salt_{order_number}"
            digest = compute_otp_digest(
                _TEST_OTP_SECRET,
                salt=salt,
                order_id=order.id,
                otp_code=otp_code,
            )
            PublicOrderOtpChallenge.objects.create(
                id=uuid.uuid4(),
                order_id=order.id,
                user_id=self.student_id,
                tenant_id=self.tenant.id,
                canteen_id=canteen_id,
                otp_hash=f"{salt}${digest}",
                expires_at=self.now + timedelta(minutes=10),
                resend_available_at=self.now,
                status="ACTIVE",
            )
        return order, intent_id

    def test_cam04_canteen_admin_mobile_qr_and_otp_handover_and_replay_rejection(self) -> None:
        order_a, _ = self._seed_order_with_intent(
            canteen_id=self.canteen_a.id,
            menu_item_id=self.item_a.id,
            order_status="READY",
            order_number=101,
            tx_ref="UTR_CAM04_101",
        )
        student_headers = self._auth(self.student_id, "stu@mobile.edu")
        admin_a_headers = self._auth(self.admin_a_id, "cadmin-a@mobile.edu")

        me_resp = self.client.get("/api/v1/accounts/me", **admin_a_headers)
        self.assertEqual(me_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(me_resp.data["role"], "CANTEEN_ADMIN")
        self.assertEqual(me_resp.data["canteen_id"], str(self.canteen_a.id))

        otp_resp = self.client.post(
            f"/api/v1/orders/{order_a.id}/request-otp",
            {},
            format="json",
            **student_headers,
        )
        self.assertEqual(otp_resp.status_code, status.HTTP_200_OK)
        otp_code = otp_resp.data["otp_code"]
        qr_payload = otp_resp.data["qr_payload"]

        # 1. Invalid OTP rejected before handover
        bad_otp = self.client.post(
            "/api/v1/orders/verify-pickup",
            {"otp_code": "000000", "preview_only": True},
            format="json",
            **admin_a_headers,
        )
        self.assertEqual(bad_otp.status_code, 422)
        self.assertEqual(bad_otp.data["code"], "INVALID_OTP")

        # 2. Preview via 6-digit OTP and via scanned QR token as CANTEEN_ADMIN
        otp_preview = self.client.post(
            "/api/v1/orders/verify-pickup",
            {"otp_code": otp_code, "preview_only": True},
            format="json",
            **admin_a_headers,
        )
        self.assertEqual(otp_preview.status_code, status.HTTP_200_OK)
        self.assertEqual(otp_preview.data["status"], "READY")
        self.assertEqual(otp_preview.data["payment_status"], "PAID")

        qr_preview = self.client.post(
            "/api/v1/orders/verify-pickup",
            {"qr_token": qr_payload, "preview_only": True},
            format="json",
            **admin_a_headers,
        )
        self.assertEqual(qr_preview.status_code, status.HTTP_200_OK)
        self.assertEqual(qr_preview.data["order_id"], str(order_a.id))
        self.assertEqual(qr_preview.data["status"], "READY")

        # 3. Complete handover via 6-digit OTP as CANTEEN_ADMIN -> marks COLLECTED & VERIFIED
        complete_resp = self.client.post(
            "/api/v1/orders/verify-pickup",
            {"otp_code": otp_code, "preview_only": False},
            format="json",
            **admin_a_headers,
        )
        self.assertEqual(complete_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(complete_resp.data["status"], "COLLECTED")
        self.assertIsNotNone(complete_resp.data["collected_at"])
        self.assertIsNotNone(complete_resp.data["otp_used_at"])

        # 4. Replaying either QR or OTP immediately rejects
        replay_qr = self.client.post(
            "/api/v1/orders/verify-pickup",
            {"qr_token": qr_payload, "preview_only": False},
            format="json",
            **admin_a_headers,
        )
        self.assertEqual(replay_qr.status_code, status.HTTP_409_CONFLICT)

        replay_otp = self.client.post(
            "/api/v1/orders/verify-pickup",
            {"otp_code": otp_code, "preview_only": False},
            format="json",
            **admin_a_headers,
        )
        self.assertEqual(replay_otp.status_code, 422)

    def test_cam07_cross_canteen_data_isolation_for_canteen_admin(self) -> None:
        order_a, intent_a_id = self._seed_order_with_intent(
            canteen_id=self.canteen_a.id,
            menu_item_id=self.item_a.id,
            order_status="READY",
            order_number=201,
            tx_ref="UTR_CA_201",
            otp_code="112233",
        )
        order_b, intent_b_id = self._seed_order_with_intent(
            canteen_id=self.canteen_b.id,
            menu_item_id=self.item_b.id,
            order_status="READY",
            order_number=202,
            tx_ref="UTR_CB_202",
            otp_code="445566",
        )
        order_b_placed, _ = self._seed_order_with_intent(
            canteen_id=self.canteen_b.id,
            menu_item_id=self.item_b.id,
            order_status="PLACED",
            order_number=203,
            tx_ref="UTR_CB_203",
        )

        collected_b = PublicOrder.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen_b.id,
            user_id=self.student_id,
            payment_status="PAID",
            status="COLLECTED",
            order_number=204,
            pickup_time="12:30",
            created_at=self.now,
        )
        review_b = PublicItemReview.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            order_id=collected_b.id,
            menu_item_id=self.item_b.id,
            user_id=self.student_id,
            rating=5,
            feedback_text="Canteen B private feedback",
            created_at=self.now,
        )

        admin_a_headers = self._auth(self.admin_a_id, "cadmin-a@mobile.edu")
        student_headers = self._auth(self.student_id, "stu@mobile.edu")
        uni_headers = self._auth(self.uni_admin_id, "uni@mobile.edu")

        # 1. Canteens list: CANTEEN_ADMIN A only sees Canteen A; ?canteen_id=B -> 403
        #    (UNI_ADMIN and STUDENT continue seeing all tenant canteens)
        canteens_a = self.client.get("/api/v1/canteens/", **admin_a_headers)
        self.assertEqual(canteens_a.status_code, status.HTTP_200_OK)
        self.assertEqual([c["id"] for c in canteens_a.data["results"]], [self.canteen_a.id])
        self.assertEqual(
            self.client.get(f"/api/v1/canteens/?canteen_id={self.canteen_b.id}", **admin_a_headers).status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(len(self.client.get("/api/v1/canteens/", **student_headers).data["results"]), 2)
        self.assertEqual(len(self.client.get("/api/v1/canteens/", **uni_headers).data["results"]), 2)

        # 2. Kitchen queue orders: only Canteen A orders visible; forged ?canteen_id=B -> 403
        queue_a = self.client.get("/api/v1/orders/kitchen-queue", **admin_a_headers)
        self.assertEqual(queue_a.status_code, status.HTTP_200_OK)
        self.assertEqual([o["id"] for o in queue_a.data["orders"]], [order_a.id])
        self.assertEqual(
            self.client.get(
                f"/api/v1/orders/kitchen-queue?canteen_id={self.canteen_b.id}",
                **admin_a_headers,
            ).status_code,
            status.HTTP_403_FORBIDDEN,
        )

        # 3. Menu items: Canteen A list has only item_a; Canteen B menu/mutating routes -> 403/404
        menu_a = self.client.get(f"/api/v1/canteens/{self.canteen_a.id}/items/", **admin_a_headers)
        self.assertEqual(menu_a.status_code, status.HTTP_200_OK)
        self.assertEqual([it["id"] for it in menu_a.data["results"]], [self.item_a.id])
        self.assertEqual(
            self.client.get(f"/api/v1/canteens/{self.canteen_b.id}/items/", **admin_a_headers).status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client.patch(
                f"/api/v1/canteens/items/{self.item_b.id}/sold-out",
                {"is_sold_out": True},
                format="json",
                **admin_a_headers,
            ).status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client.patch(
                f"/api/v1/canteens/items/{self.item_b.id}/special",
                {
                    "is_special": True,
                    "special_tag": "Leak",
                    "special_expires_at": (self.now + timedelta(hours=2)).isoformat(),
                },
                format="json",
                **admin_a_headers,
            ).status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client.patch(
                f"/api/v1/canteens/{self.canteen_a.id}/items/{self.item_b.id}/",
                {"name": "Tampered"},
                format="json",
                **admin_a_headers,
            ).status_code,
            status.HTTP_404_NOT_FOUND,
        )

        # 4. Cross-canteen order actions & handover blocked
        qr_b = json.dumps({"order_id": str(order_b.id), "otp": "445566"})
        self.assertEqual(
            self.client.post(
                "/api/v1/orders/verify-pickup",
                {"qr_token": qr_b, "preview_only": True},
                format="json",
                **admin_a_headers,
            ).status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client.post(
                "/api/v1/orders/verify-pickup",
                {"otp_code": "445566", "preview_only": True},
                format="json",
                **admin_a_headers,
            ).status_code,
            422,
        )
        self.assertEqual(
            self.client.patch(
                f"/api/v1/orders/{order_b.id}/status",
                {"status": "READY"},
                format="json",
                **admin_a_headers,
            ).status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client.post(
                "/api/v1/orders/batch-prepare",
                {"order_ids": [str(order_b_placed.id)]},
                format="json",
                **admin_a_headers,
            ).status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client.post(
                f"/api/v1/orders/{order_b.id}/reset-otp",
                {},
                format="json",
                **admin_a_headers,
            ).status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client.post(
                f"/api/v1/orders/{order_b.id}/override-collection",
                {"reason": "Cross canteen probe"},
                format="json",
                **admin_a_headers,
            ).status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client.post(
                f"/api/v1/orders/{order_b.id}/no-show",
                {},
                format="json",
                **admin_a_headers,
            ).status_code,
            status.HTTP_403_FORBIDDEN,
        )

        # 5. Payments, reviews, staff, schedule, tax, inventory scoped strictly to Canteen A
        intents_a = self.client.get("/api/v1/payments/intents", **admin_a_headers)
        self.assertEqual(intents_a.status_code, status.HTTP_200_OK)
        self.assertEqual([r["id"] for r in intents_a.data["results"]], [str(intent_a_id)])
        self.assertNotEqual(str(intent_b_id), str(intent_a_id))
        self.assertEqual(
            self.client.get(
                f"/api/v1/payments/intents?canteen_id={self.canteen_b.id}",
                **admin_a_headers,
            ).status_code,
            status.HTTP_403_FORBIDDEN,
        )

        reviews_a = self.client.get("/api/v1/reviews/", **admin_a_headers)
        self.assertEqual(reviews_a.status_code, status.HTTP_200_OK)
        self.assertEqual(reviews_a.data["results"], [])
        self.assertEqual(
            self.client.get(
                f"/api/v1/reviews/?canteen_id={self.canteen_b.id}",
                **admin_a_headers,
            ).status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client.post(
                f"/api/v1/reviews/{review_b.id}/reply",
                {"admin_reply": "Cross canteen reply"},
                format="json",
                **admin_a_headers,
            ).status_code,
            status.HTTP_403_FORBIDDEN,
        )

        staff_a = self.client.get("/api/v1/accounts/staff", **admin_a_headers)
        self.assertEqual(staff_a.status_code, status.HTTP_200_OK)
        self.assertEqual([s["id"] for s in staff_a.data["results"]], [self.staff_a_id])
        self.assertEqual(
            self.client.get(
                f"/api/v1/accounts/staff?canteen_id={self.canteen_b.id}",
                **admin_a_headers,
            ).status_code,
            status.HTTP_403_FORBIDDEN,
        )

        for route in ("schedule", "tax-config", "inventory/products"):
            self.assertEqual(
                self.client.get(
                    f"/api/v1/canteens/{self.canteen_b.id}/{route}",
                    **admin_a_headers,
                ).status_code,
                status.HTTP_403_FORBIDDEN,
            )

    def test_expo_web_dev_cors_origins_and_preflight(self) -> None:
        if settings.DEBUG:
            self.assertIn("http://localhost:8081", settings.CORS_ALLOWED_ORIGINS)
            self.assertIn("http://127.0.0.1:8081", settings.CORS_ALLOWED_ORIGINS)
            preflight = self.client.options(
                "/api/v1/auth/login",
                HTTP_ORIGIN="http://192.168.3.31:8081",
                HTTP_ACCESS_CONTROL_REQUEST_METHOD="POST",
                HTTP_ACCESS_CONTROL_REQUEST_HEADERS="content-type,authorization",
            )
            self.assertEqual(
                preflight.headers.get("Access-Control-Allow-Origin"),
                "http://192.168.3.31:8081",
            )
        else:
            self.assertNotIn("http://192.168.3.31:8081", settings.CORS_ALLOWED_ORIGINS)

    @override_settings(DEBUG=False, SECURE_SSL_REDIRECT=False)
    def test_missing_daily_sales_report_returns_json_404_not_500_when_debug_false(self) -> None:
        """Missing endpoints (like optional daily-sales) must return 404 JSON, never crash handler404 to 500."""
        admin_a_headers = self._auth(self.admin_a_id, "cadmin-a@mobile.edu")
        resp = self.client.get(
            f"/api/v1/canteens/{self.canteen_a.id}/reports/daily-sales?date=2026-12-19",
            secure=True,
            **admin_a_headers,
        )
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(resp.json(), {"error": "Not found.", "code": "NOT_FOUND"})
