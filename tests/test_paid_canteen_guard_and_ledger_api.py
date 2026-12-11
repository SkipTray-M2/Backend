"""Tests for BE1 asg - 4: Paid-Canteen Order Guard & Tenant Intents Read API."""

from __future__ import annotations

import ast
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

from django.db import connection
from django.test import SimpleTestCase, override_settings
from django.urls import include, path, re_path
from rest_framework import status
from rest_framework.test import APITestCase

from domain.payments.entities import PaymentProvider, PaymentStatus
from infrastructure.persistence.models import (
    PublicCanteen,
    PublicCanteenOrder,
    PublicProfile,
    PublicTenant,
)
from infrastructure.persistence.payment_models import PaymentIntentModel
from interface.v1.orders.views import OrderPlaceView
from interface.v1.tests import (
    TEST_JWT_SECRET,
    _build_ddl_statements,
    _make_supabase_jwt,
)

urlpatterns = [
    path("api/v1/payments/", include("interface.v1.payments.urls")),
    re_path(r"^api/v1/orders/?$", OrderPlaceView.as_view(), name="orders-place"),
]

FORBIDDEN_APPLICATION_ROOTS = {
    "django",
    "rest_framework",
    "requests",
    "supabase",
    "httpx",
    "aiohttp",
    "urllib3",
    "infrastructure",
    "interface",
}

EXPECTED_RECORD_KEYS = {
    "id",
    "canteen_id",
    "canteen_name",
    "user_id",
    "provider",
    "provider_order_id",
    "transaction_reference_number",
    "subtotal_paise",
    "gst_rate_percent",
    "gst_amount_paise",
    "cgst_paise",
    "sgst_paise",
    "igst_paise",
    "is_tax_inclusive",
    "amount_paise",
    "currency",
    "status",
    "order_id",
    "expires_at",
    "created_at",
}


class PaymentListApplicationBoundaryTests(SimpleTestCase):
    """Ensure application/payments/list_intents.py has zero framework or infra imports."""

    def test_list_intents_has_no_forbidden_imports(self) -> None:
        target = (
            Path(__file__).resolve().parent.parent
            / "application"
            / "payments"
            / "list_intents.py"
        )
        tree = ast.parse(target.read_text(encoding="utf-8"), filename=str(target))
        for node in ast.walk(tree):
            roots: list[str] = []
            if isinstance(node, ast.Import):
                roots = [alias.name.split(".")[0] for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                roots = [node.module.split(".")[0]]
            for root in roots:
                self.assertNotIn(
                    root,
                    FORBIDDEN_APPLICATION_ROOTS,
                    msg=f"Forbidden import '{root}' in {target}:{node.lineno}",
                )


@override_settings(
    ROOT_URLCONF=__name__,
    SUPABASE_JWT_SECRET=TEST_JWT_SECRET,
    SUPABASE_URL="",
    SECURE_SSL_REDIRECT=False,
)
class PaidCanteenGuardAndLedgerApiTests(APITestCase):
    """Integration tests for paid-canteen guard and GET /api/v1/payments/intents."""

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
            canteen_cols = {
                col.name
                for col in connection.introspection.get_table_description(cursor, "canteens")
            }
            if "is_paid_canteen" not in canteen_cols:
                cursor.execute(
                    "ALTER TABLE canteens ADD COLUMN is_paid_canteen BOOLEAN NOT NULL DEFAULT FALSE"
                )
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

    @classmethod
    def tearDownClass(cls) -> None:
        is_postgres = connection.vendor == "postgresql"
        cascade = " CASCADE" if is_postgres else ""
        with connection.cursor() as cursor:
            cursor.execute(f"DROP TABLE IF EXISTS payment_intents{cascade}")
            if is_postgres:
                cursor.execute("DROP TABLE IF EXISTS auth.users CASCADE")
            for table in (
                "order_security_audit_log",
                "admin_provisioning_audit_log",
                "orders",
                "canteens",
                "profiles",
                "tenant_settings",
                "tenants",
            ):
                cursor.execute(f"DROP TABLE IF EXISTS {table}{cascade}")
        super().tearDownClass()

    def setUp(self) -> None:
        now = datetime.now(UTC)
        self.tenant_a = PublicTenant.objects.create(
            id=uuid.uuid4(),
            name="Uni Alpha",
            slug="uni-alpha",
            is_active=True,
            created_at=now,
        )
        self.tenant_b = PublicTenant.objects.create(
            id=uuid.uuid4(),
            name="Uni Beta",
            slug="uni-beta",
            is_active=True,
            created_at=now,
        )

        self.paid_canteen = PublicCanteen.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_a.id,
            name="Paid Central Mess",
            code="PCM",
            is_active=True,
        )
        self.free_canteen = PublicCanteen.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_a.id,
            name="Cash Juice Bar",
            code="CJB",
            is_active=True,
        )
        self.tenant_b_canteen = PublicCanteen.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_b.id,
            name="Beta Cafe",
            code="BC",
            is_active=True,
        )
        with connection.cursor() as cursor:
            db_paid_id = (
                self.paid_canteen.id.hex
                if connection.vendor == "sqlite"
                else str(self.paid_canteen.id)
            )
            cursor.execute(
                "UPDATE canteens SET is_paid_canteen = TRUE WHERE id = %s",
                [db_paid_id],
            )

        self.student_id = uuid.uuid4()
        self.other_student_id = uuid.uuid4()
        self.uni_admin_id = uuid.uuid4()
        self.canteen_admin_id = uuid.uuid4()

        PublicProfile.objects.create(
            id=self.student_id,
            name="Student One",
            role="STUDENT",
            tenant_id=self.tenant_a.id,
            must_change_password=False,
        )
        PublicProfile.objects.create(
            id=self.uni_admin_id,
            name="Uni Admin",
            role="UNI_ADMIN",
            tenant_id=self.tenant_a.id,
            must_change_password=False,
        )
        PublicProfile.objects.create(
            id=self.canteen_admin_id,
            name="Canteen Admin",
            role="CANTEEN_ADMIN",
            tenant_id=self.tenant_a.id,
            canteen_id=self.paid_canteen.id,
            must_change_password=False,
        )

        self.student_token = _make_supabase_jwt(self.student_id, "student@uni.edu")
        self.uni_admin_token = _make_supabase_jwt(self.uni_admin_id, "uniadmin@uni.edu")
        self.canteen_admin_token = _make_supabase_jwt(self.canteen_admin_id, "cadmin@uni.edu")

        self.confirmed_order_id = uuid.uuid4()
        self.intent_confirmed = PaymentIntentModel.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_a.id,
            canteen_id=self.paid_canteen.id,
            user_id=self.student_id,
            idempotency_key=str(uuid.uuid4()),
            request_hash="hash-1",
            cart_snapshot=[],
            pickup_slot=now + timedelta(minutes=30),
            subtotal_paise=12500,
            gst_rate_percent=Decimal("5.00"),
            gst_amount_paise=595,
            amount_paise=12500,
            is_tax_inclusive=True,
            currency="INR",
            provider=PaymentProvider.ZOHO_PAY.value,
            provider_order_id="zp_order_confirmed",
            status=PaymentStatus.PAID.value,
            order_id=self.confirmed_order_id,
            transaction_reference_number="zp_tx_confirmed_1",
            expires_at=now + timedelta(minutes=5),
        )
        self.intent_refund_required = PaymentIntentModel.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_a.id,
            canteen_id=self.paid_canteen.id,
            user_id=self.student_id,
            idempotency_key=str(uuid.uuid4()),
            request_hash="hash-2",
            cart_snapshot=[],
            pickup_slot=now + timedelta(minutes=30),
            subtotal_paise=8000,
            gst_rate_percent=Decimal("5.00"),
            gst_amount_paise=381,
            amount_paise=8000,
            is_tax_inclusive=True,
            currency="INR",
            provider=PaymentProvider.ZOHO_PAY.value,
            provider_order_id="zp_order_refund",
            status=PaymentStatus.REFUND_REQUIRED.value,
            order_id=uuid.uuid4(),  # Must serialize as null when not PAID
            transaction_reference_number="zp_tx_refund_1",
            expires_at=now + timedelta(minutes=5),
        )
        self.intent_pending = PaymentIntentModel.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_a.id,
            canteen_id=self.paid_canteen.id,
            user_id=self.student_id,
            idempotency_key=str(uuid.uuid4()),
            request_hash="hash-3",
            cart_snapshot=[],
            pickup_slot=now + timedelta(minutes=30),
            subtotal_paise=5000,
            gst_rate_percent=Decimal("5.00"),
            gst_amount_paise=238,
            amount_paise=5000,
            is_tax_inclusive=True,
            currency="INR",
            provider=PaymentProvider.ZOHO_PAY.value,
            provider_order_id="zp_order_pending",
            status=PaymentStatus.PENDING.value,
            order_id=None,
            expires_at=now + timedelta(minutes=5),
        )
        self.intent_other_tenant = PaymentIntentModel.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_b.id,
            canteen_id=self.tenant_b_canteen.id,
            user_id=self.other_student_id,
            idempotency_key=str(uuid.uuid4()),
            request_hash="hash-4",
            cart_snapshot=[],
            pickup_slot=now + timedelta(minutes=30),
            subtotal_paise=9900,
            gst_rate_percent=Decimal("5.00"),
            gst_amount_paise=471,
            amount_paise=9900,
            is_tax_inclusive=True,
            currency="INR",
            provider=PaymentProvider.ZOHO_PAY.value,
            provider_order_id="zp_order_other_tenant",
            status=PaymentStatus.REFUND_REQUIRED.value,
            order_id=None,
            expires_at=now + timedelta(minutes=5),
        )

    def _order_payload(self, canteen_id: uuid.UUID, **extra) -> dict:
        payload = {
            "canteen_id": str(canteen_id),
            "pickup_time": "12:30",
            "is_takeaway": False,
            "idempotency_key": str(uuid.uuid4()),
            "items": [{"menu_item_id": str(uuid.uuid4()), "quantity": 1}],
        }
        payload.update(extra)
        return payload

    def test_paid_canteen_rejects_order_without_confirmed_intent(self) -> None:
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.student_token}")

        with patch("interface.v1.orders.views.build_use_cases") as mock_uc:
            # Missing payment_intent_id
            resp_missing = self.client.post(
                "/api/v1/orders/",
                self._order_payload(self.paid_canteen.id),
                format="json",
            )
            # Unpaid (PENDING) payment_intent_id
            resp_initiated = self.client.post(
                "/api/v1/orders/",
                self._order_payload(
                    self.paid_canteen.id,
                    payment_intent_id=str(self.intent_pending.id),
                ),
                format="json",
            )

        self.assertEqual(resp_missing.status_code, 402)
        self.assertEqual(resp_missing.json()["code"], "PAYMENT_REQUIRED")
        self.assertEqual(resp_initiated.status_code, 402)
        self.assertEqual(resp_initiated.json()["code"], "PAYMENT_REQUIRED")
        mock_uc.assert_not_called()
        self.assertEqual(PublicCanteenOrder.objects.count(), 0)

    def test_paid_canteen_allows_order_with_confirmed_intent(self) -> None:
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.student_token}")
        fake_use_case = MagicMock()
        fake_use_case.execute.return_value = {"id": str(uuid.uuid4()), "status": "PLACED"}

        with patch(
            "interface.v1.orders.views.build_use_cases",
            return_value={"place_order": fake_use_case},
        ):
            resp = self.client.post(
                "/api/v1/orders/",
                self._order_payload(
                    self.paid_canteen.id,
                    payment_intent_id=str(self.intent_confirmed.id),
                ),
                format="json",
            )

        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        fake_use_case.execute.assert_called_once()

    def test_non_paid_canteen_succeeds_without_payment_intent(self) -> None:
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.student_token}")
        fake_use_case = MagicMock()
        fake_use_case.execute.return_value = {"id": str(uuid.uuid4()), "status": "PLACED"}

        with patch(
            "interface.v1.orders.views.build_use_cases",
            return_value={"place_order": fake_use_case},
        ):
            resp = self.client.post(
                "/api/v1/orders/",
                self._order_payload(self.free_canteen.id),
                format="json",
            )

        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        fake_use_case.execute.assert_called_once()

    def test_uni_admin_lists_tenant_isolated_intents_with_schema(self) -> None:
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.uni_admin_token}")

        resp = self.client.get("/api/v1/payments/intents")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        body = resp.json()
        self.assertEqual(body["count"], 3)
        self.assertEqual(body["page"], 1)
        self.assertEqual(body["page_size"], 20)

        returned_ids = {item["id"] for item in body["results"]}
        self.assertNotIn(str(self.intent_other_tenant.id), returned_ids)
        self.assertEqual(
            returned_ids,
            {
                str(self.intent_confirmed.id),
                str(self.intent_refund_required.id),
                str(self.intent_pending.id),
            },
        )

        by_id = {item["id"]: item for item in body["results"]}
        for item in body["results"]:
            self.assertEqual(set(item.keys()), EXPECTED_RECORD_KEYS)
            self.assertEqual(item["canteen_name"], "Paid Central Mess")

        self.assertEqual(
            by_id[str(self.intent_confirmed.id)]["order_id"],
            str(self.confirmed_order_id),
        )
        self.assertIsNone(by_id[str(self.intent_refund_required.id)]["order_id"])
        self.assertIsNone(by_id[str(self.intent_pending.id)]["order_id"])

    def test_uni_admin_filters_by_status_refund_required(self) -> None:
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.uni_admin_token}")

        resp = self.client.get("/api/v1/payments/intents?status=REFUND_REQUIRED")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        body = resp.json()
        self.assertEqual(body["count"], 1)
        self.assertEqual(body["results"][0]["id"], str(self.intent_refund_required.id))
        self.assertEqual(body["results"][0]["status"], "REFUND_REQUIRED")

    def test_student_and_cross_tenant_queries_return_403(self) -> None:
        # Student token -> 403
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.student_token}")
        student_resp = self.client.get("/api/v1/payments/intents")
        self.assertEqual(student_resp.status_code, status.HTTP_403_FORBIDDEN)

        # Cross-tenant header mismatch -> 403
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.uni_admin_token}")
        cross_tenant_resp = self.client.get(
            "/api/v1/payments/intents",
            HTTP_X_TENANT_ID=str(self.tenant_b.id),
        )
        self.assertEqual(cross_tenant_resp.status_code, status.HTTP_403_FORBIDDEN)

        # Canteen admin querying another canteen -> 403
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.canteen_admin_token}")
        cross_canteen_resp = self.client.get(
            f"/api/v1/payments/intents?canteen_id={self.free_canteen.id}"
        )
        self.assertEqual(cross_canteen_resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_uni_admin_lists_transaction_reference_and_gst_split_fields(self) -> None:
        now = datetime.now(UTC)
        zero_gst_intent = PaymentIntentModel.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_a.id,
            canteen_id=self.free_canteen.id,
            user_id=self.student_id,
            idempotency_key=str(uuid.uuid4()),
            request_hash="hash-zero-gst",
            cart_snapshot=[],
            pickup_slot=now + timedelta(minutes=30),
            subtotal_paise=4000,
            gst_rate_percent=Decimal("0.00"),
            gst_amount_paise=0,
            amount_paise=4000,
            is_tax_inclusive=False,
            currency="INR",
            provider=PaymentProvider.ZOHO_PAY.value,
            provider_order_id="zp_order_zero_gst",
            status=PaymentStatus.PAID.value,
            order_id=uuid.uuid4(),
            transaction_reference_number=None,
            expires_at=now + timedelta(minutes=5),
        )

        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.uni_admin_token}")
        resp = self.client.get("/api/v1/payments/intents")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        by_id = {item["id"]: item for item in resp.json()["results"]}

        confirmed = by_id[str(self.intent_confirmed.id)]
        self.assertEqual(confirmed["transaction_reference_number"], "zp_tx_confirmed_1")
        self.assertEqual(confirmed["subtotal_paise"], 12500)
        self.assertEqual(confirmed["gst_rate_percent"], "5.00")
        self.assertEqual(confirmed["gst_amount_paise"], 595)
        self.assertEqual(confirmed["cgst_paise"], 297)
        self.assertEqual(confirmed["sgst_paise"], 298)
        self.assertEqual(confirmed["igst_paise"], 0)
        self.assertEqual(
            confirmed["cgst_paise"] + confirmed["sgst_paise"] + confirmed["igst_paise"],
            confirmed["gst_amount_paise"],
        )
        self.assertTrue(confirmed["is_tax_inclusive"])

        pending = by_id[str(self.intent_pending.id)]
        self.assertIsNone(pending["transaction_reference_number"])
        self.assertEqual(pending["gst_amount_paise"], 238)
        self.assertEqual(pending["cgst_paise"], 119)
        self.assertEqual(pending["sgst_paise"], 119)
        self.assertEqual(pending["igst_paise"], 0)

        zero_gst = by_id[str(zero_gst_intent.id)]
        self.assertIsNone(zero_gst["transaction_reference_number"])
        self.assertEqual(zero_gst["gst_rate_percent"], "0.00")
        self.assertEqual(zero_gst["gst_amount_paise"], 0)
        self.assertEqual(zero_gst["cgst_paise"], 0)
        self.assertEqual(zero_gst["sgst_paise"], 0)
        self.assertEqual(zero_gst["igst_paise"], 0)
        self.assertFalse(zero_gst["is_tax_inclusive"])

    def test_pagination_empty_results_and_invalid_filters(self) -> None:
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.uni_admin_token}")

        page1 = self.client.get("/api/v1/payments/intents?page=1&page_size=2")
        self.assertEqual(page1.status_code, status.HTTP_200_OK)
        self.assertEqual(page1.json()["count"], 3)
        self.assertEqual(len(page1.json()["results"]), 2)

        page2 = self.client.get("/api/v1/payments/intents?page=2&page_size=2")
        self.assertEqual(page2.status_code, status.HTTP_200_OK)
        self.assertEqual(page2.json()["count"], 3)
        self.assertEqual(len(page2.json()["results"]), 1)

        empty_resp = self.client.get(
            f"/api/v1/payments/intents?canteen_id={self.free_canteen.id}"
        )
        self.assertEqual(empty_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(empty_resp.json()["count"], 0)
        self.assertEqual(empty_resp.json()["results"], [])

        for bad_qs in (
            "status=BOGUS",
            "page=0",
            "page=abc",
            "page_size=101",
            "canteen_id=not-a-uuid",
        ):
            bad_resp = self.client.get(f"/api/v1/payments/intents?{bad_qs}")
            self.assertEqual(bad_resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_unauthenticated_and_super_admin_without_tenant_rejected(self) -> None:
        self.client.credentials()
        unauth_resp = self.client.get("/api/v1/payments/intents")
        self.assertEqual(unauth_resp.status_code, status.HTTP_401_UNAUTHORIZED)

        super_admin_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=super_admin_id,
            name="Super Admin",
            role="SUPER_ADMIN",
            tenant_id=None,
            must_change_password=False,
        )
        super_token = _make_supabase_jwt(super_admin_id, "super@skiptray.in")
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {super_token}")
        super_resp = self.client.get(
            "/api/v1/payments/intents",
            HTTP_X_TENANT_ID=str(self.tenant_a.id),
        )
        self.assertEqual(super_resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_reconciliation_persists_transaction_reference_and_avoids_n_plus_one(self) -> None:
        from infrastructure.payments.read_repository import DjangoPaymentIntentReadRepository
        from infrastructure.payments.repositories import DjangoPaymentIntentRepository

        repo = DjangoPaymentIntentRepository()
        updated = repo.update_intent_reconciliation(
            intent_id=self.intent_pending.id,
            status=PaymentStatus.PAID.value,
            order_id=uuid.uuid4(),
            transaction_reference_number="zp_tx_reconciled_99",
        )
        self.assertIsNotNone(updated)
        self.assertEqual(updated["transaction_reference_number"], "zp_tx_reconciled_99")

        read_repo = DjangoPaymentIntentReadRepository()
        with self.assertNumQueries(3):
            records, total = read_repo.list_by_tenant(tenant_id=self.tenant_a.id)
        self.assertEqual(total, 3)
        by_id = {r.id: r for r in records}
        self.assertEqual(
            by_id[self.intent_pending.id].transaction_reference_number,
            "zp_tx_reconciled_99",
        )


@override_settings(
    ROOT_URLCONF="config.urls",
    SUPABASE_JWT_SECRET=TEST_JWT_SECRET,
    SUPABASE_URL="",
    SECURE_SSL_REDIRECT=False,
)
class LiveOrderRoutingPaymentGuardTests(PaidCanteenGuardAndLedgerApiTests):
    """Verify live POST /api/v1/orders/ routing enforces the 402 payment guard."""

    def test_live_orders_url_resolves_guarded_order_place_view(self) -> None:
        from django.urls import resolve

        match = resolve("/api/v1/orders/")
        self.assertIs(match.func.view_class, OrderPlaceView)
