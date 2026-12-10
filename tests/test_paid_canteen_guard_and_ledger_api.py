"""Tests for BE1 asg - 4: Paid-Canteen Order Guard & Tenant Intents Read API."""

from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch
import uuid

from django.db import connection
from django.test import SimpleTestCase, override_settings
from django.urls import include, path, re_path
from rest_framework import status
from rest_framework.test import APITestCase

from domain.payments.entities import PaymentProvider, PaymentStatus
from application.orders.consumer_use_cases import PlaceOrderUseCase
from infrastructure.persistence.models import (
    PublicCanteen,
    PublicCanteenOrder,
    PublicProfile,
    PublicTenant,
)
from infrastructure.persistence.payment_models import PaymentIntentModel
from interface.v1.orders.views import OrderPlaceView
from interface.v1.tests import TEST_JWT_SECRET, _build_ddl_statements, _make_supabase_jwt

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
        with connection.cursor() as cursor:
            for ddl in _build_ddl_statements(connection.vendor == "postgresql"):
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
                """
                CREATE TABLE IF NOT EXISTS payment_intents (
                    id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    canteen_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    request_hash TEXT NOT NULL,
                    cart_snapshot TEXT NOT NULL,
                    pickup_slot TIMESTAMP NOT NULL,
                    subtotal_paise INTEGER NOT NULL DEFAULT 0,
                    gst_rate_percent DECIMAL NOT NULL DEFAULT 0,
                    gst_amount_paise INTEGER NOT NULL DEFAULT 0,
                    is_tax_inclusive BOOLEAN NOT NULL DEFAULT TRUE,
                    amount_paise INTEGER NOT NULL,
                    currency TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    provider_order_id TEXT UNIQUE NOT NULL,
                    payment_session_id TEXT NOT NULL,
                    upi_uri TEXT NOT NULL,
                    payment_url TEXT NOT NULL,
                    status TEXT NOT NULL,
                    order_id TEXT,
                    expires_at TIMESTAMP NOT NULL,
                    created_at TIMESTAMP NOT NULL
                )
                """
            )

    @classmethod
    def tearDownClass(cls) -> None:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS payment_intents")
            if connection.vendor == "postgresql":
                cursor.execute("DROP TABLE IF EXISTS auth.users")
            for table in (
                "order_security_audit_log",
                "admin_provisioning_audit_log",
                "orders",
                "canteens",
                "profiles",
                "tenant_settings",
                "tenants",
            ):
                cursor.execute(f"DROP TABLE IF EXISTS {table}")
        super().tearDownClass()

    def setUp(self) -> None:
        now = datetime.now(timezone.utc)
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
            canteen_id_param = (
                str(self.paid_canteen.id)
                if connection.vendor == "postgresql"
                else self.paid_canteen.id.hex
            )
            cursor.execute(
                "UPDATE canteens SET is_paid_canteen = TRUE WHERE id = %s",
                [canteen_id_param],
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
            amount_paise=12500,
            currency="INR",
            provider=PaymentProvider.CASHFREE.value,
            provider_order_id="cf_order_confirmed",
            status=PaymentStatus.CONFIRMED.value,
            order_id=self.confirmed_order_id,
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
            amount_paise=8000,
            currency="INR",
            provider=PaymentProvider.ZOHO_PAY.value,
            provider_order_id="zp_order_refund",
            status=PaymentStatus.REFUND_REQUIRED.value,
            order_id=uuid.uuid4(),  # Must serialize as null when not CONFIRMED
            expires_at=now + timedelta(minutes=5),
        )
        self.intent_initiated = PaymentIntentModel.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_a.id,
            canteen_id=self.paid_canteen.id,
            user_id=self.student_id,
            idempotency_key=str(uuid.uuid4()),
            request_hash="hash-3",
            cart_snapshot=[],
            pickup_slot=now + timedelta(minutes=30),
            amount_paise=5000,
            currency="INR",
            provider=PaymentProvider.CASHFREE.value,
            provider_order_id="cf_order_initiated",
            status=PaymentStatus.INITIATED.value,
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
            amount_paise=9900,
            currency="INR",
            provider=PaymentProvider.CASHFREE.value,
            provider_order_id="cf_order_other_tenant",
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
            # Unconfirmed (INITIATED) payment_intent_id
            resp_initiated = self.client.post(
                "/api/v1/orders/",
                self._order_payload(
                    self.paid_canteen.id,
                    payment_intent_id=str(self.intent_initiated.id),
                ),
                format="json",
            )

        self.assertEqual(resp_missing.status_code, 402)
        self.assertEqual(resp_missing.json()["code"], "PAYMENT_REQUIRED")
        self.assertEqual(resp_initiated.status_code, 402)
        self.assertEqual(resp_initiated.json()["code"], "PAYMENT_REQUIRED")
        mock_uc.assert_not_called()
        self.assertEqual(PublicCanteenOrder.objects.count(), 0)

    def test_order_api_rejects_six_total_units(self) -> None:
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.student_token}")
        items = [
            {"menu_item_id": str(uuid.uuid4()), "quantity": 3},
            {"menu_item_id": str(uuid.uuid4()), "quantity": 3},
        ]
        use_case = PlaceOrderUseCase(
            MagicMock(),
            MagicMock(),
            MagicMock(),
            MagicMock(),
            MagicMock(),
            MagicMock(),
            MagicMock(),
            MagicMock(),
        )
        with patch(
            "interface.v1.orders.views.build_use_cases",
            return_value={"place_order": use_case},
        ):
            response = self.client.post(
                "/api/v1/orders/",
                self._order_payload(self.free_canteen.id, items=items),
                format="json",
            )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["code"], "MAX_ITEMS_EXCEEDED")

    def test_payment_intent_api_rejects_six_total_units(self) -> None:
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.student_token}")
        payload = {
            "canteen_id": str(self.paid_canteen.id),
            "pickup_slot": (datetime.now(timezone.utc) + timedelta(minutes=45)).isoformat(),
            "items": [
                {"menu_item_id": str(uuid.uuid4()), "quantity": 3},
                {"menu_item_id": str(uuid.uuid4()), "quantity": 3},
            ],
        }
        response = self.client.post(
            "/api/v1/payments/intents/",
            payload,
            format="json",
            HTTP_IDEMPOTENCY_KEY="over-limit-payment",
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["code"], "MAX_ITEMS_EXCEEDED")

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
                str(self.intent_initiated.id),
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
        self.assertIsNone(by_id[str(self.intent_initiated.id)]["order_id"])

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
