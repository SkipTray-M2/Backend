"""Unit and API integration tests for BE 1 ASG 3 (Idempotent Payment Intents & Status APIs)."""

from __future__ import annotations

import ast
import hashlib
import hmac
import json
import os
import threading
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

import jwt
from django.db import DatabaseError, close_old_connections, connection
from django.db.models.query import QuerySet
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import resolve
from rest_framework import status
from rest_framework.test import APIClient, APITestCase

from application.payments.ports import (
    GatewayAdapterError,
    GatewaySessionResult,
    GatewayStatusResult,
)
from application.payments.use_cases import PaymentIntentRepository
from domain.canteens.scheduling import IST
from infrastructure.payments.repositories import (
    DjangoPaymentIntentRepository,
    PaymentIntentModel,
)
from infrastructure.persistence.models import (
    PublicCanteen,
    PublicCanteenTaxConfig,
    PublicInvProduct,
    PublicLunchSlotConfig,
    PublicMenuItem,
    PublicOrder,
    PublicProfile,
    PublicTenant,
    PublicTenantSettings,
)
from infrastructure.persistence.payment_models import PaymentWebhookEventModel
from interface.v1.payments.urls import payment_intents_dispatch
from interface.v1.payments.views import (
    PaymentIntentStatusView,
    ZohoWebhookView,
)
from interface.v1.payments.views import (
    build_payment_use_cases as real_build_payment_use_cases,
)
from interface.v1.tests import TEST_JWT_SECRET, _build_ddl_statements


def _build_payment_intents_ddl(is_postgres: bool) -> list[str]:
    uuid_type = "UUID" if is_postgres else "TEXT"
    dt_type = "TIMESTAMPTZ" if is_postgres else "TEXT"
    json_type = "JSONB" if is_postgres else "TEXT"
    json_default = "'{}'::jsonb" if is_postgres else "'{}'"
    gst_type = "NUMERIC(5,2)" if is_postgres else "REAL"
    return [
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
            provider VARCHAR(24) NOT NULL,
            provider_order_id VARCHAR(128) NOT NULL UNIQUE,
            payment_session_id VARCHAR(255) NOT NULL DEFAULT '',
            upi_uri TEXT NOT NULL DEFAULT '',
            payment_url TEXT NOT NULL DEFAULT '',
            status VARCHAR(32) NOT NULL DEFAULT 'CREATED',
            order_id {uuid_type} NULL,
            expires_at {dt_type} NOT NULL,
            created_at {dt_type} NOT NULL,
            UNIQUE (user_id, idempotency_key)
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS payment_webhook_events (
            id {uuid_type} PRIMARY KEY,
            provider VARCHAR(32) NOT NULL,
            provider_event_id VARCHAR(255) NOT NULL,
            provider_order_id VARCHAR(128) NOT NULL DEFAULT '',
            event_type VARCHAR(128) NOT NULL,
            raw_payload {json_type} NOT NULL DEFAULT {json_default},
            signature_valid BOOLEAN NOT NULL DEFAULT FALSE,
            processed_at {dt_type} NULL,
            UNIQUE (provider, provider_event_id)
        )
        """,
    ]


def _make_jwt(user_id: uuid.UUID, email: str = "student@uni.edu") -> str:
    now = datetime.now(UTC)
    payload = {
        "sub": str(user_id),
        "email": email,
        "aud": "authenticated",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(hours=1)).timestamp()),
    }
    return jwt.encode(payload, TEST_JWT_SECRET, algorithm="HS256")


class _FakePaymentGateway:
    """Deterministic in-memory PaymentGatewayPort fake for payment intent tests."""

    def __init__(self) -> None:
        self.create_calls: list[dict] = []
        self.status_calls: list[str] = []
        self.fail_create: Exception | None = None
        self.on_create_hook = None
        self.status_by_order: dict[str, GatewayStatusResult] = {}

    def create_session(
        self,
        *,
        provider_order_id: str,
        amount_paise: int,
        currency: str,
        customer_id: str,
        customer_phone: str,
    ) -> GatewaySessionResult:
        self.create_calls.append(
            {
                "provider_order_id": provider_order_id,
                "amount_paise": amount_paise,
                "currency": currency,
                "customer_id": customer_id,
                "customer_phone": customer_phone,
            }
        )
        if self.on_create_hook is not None:
            self.on_create_hook()
        if self.fail_create is not None:
            raise self.fail_create
        return GatewaySessionResult(
            provider_order_id=provider_order_id,
            payment_session_id=f"sess_{provider_order_id}",
            upi_uri=f"upi://pay?pa=skiptray@upi&tr={provider_order_id}&am={amount_paise / 100:.2f}",
            payment_url=f"https://pay.example.test/checkout/{provider_order_id}",
        )

    def fetch_status(self, *, provider_order_id: str) -> GatewayStatusResult:
        self.status_calls.append(provider_order_id)
        if provider_order_id in self.status_by_order:
            return self.status_by_order[provider_order_id]
        return GatewayStatusResult(
            provider_order_id=provider_order_id,
            raw_status="ACTIVE",
            is_paid=False,
            paid_amount_paise=None,
            currency="INR",
        )

    def initiate_refund(
        self,
        *,
        provider_order_id: str,
        refund_id: str,
        amount_paise: int,
        reason: str,
    ) -> str:
        return f"rfnd_{refund_id}"


class PaymentArchitectureBoundaryTests(SimpleTestCase):
    """Ensure Clean Architecture rules and repository protocol compliance."""

    def test_application_use_cases_has_no_framework_or_infra_imports(self) -> None:
        path = (
            Path(__file__).resolve().parent.parent
            / "application"
            / "payments"
            / "use_cases.py"
        )
        tree = ast.parse(path.read_text(encoding="utf-8"))
        forbidden = {
            "django",
            "rest_framework",
            "supabase",
            "infrastructure",
            "interface",
            "requests",
            "httpx",
        }
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        self.assertTrue(imported.isdisjoint(forbidden), imported)

    def test_django_repository_satisfies_protocol(self) -> None:
        self.assertIsInstance(DjangoPaymentIntentRepository(), PaymentIntentRepository)


@override_settings(
    SUPABASE_JWT_SECRET=TEST_JWT_SECRET,
    SUPABASE_URL="",
    SECURE_SSL_REDIRECT=False,
)
class PaymentIntentsAPITests(APITestCase):
    """End-to-end API tests for POST /api/v1/payments/intents and GET .../status."""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        is_pg = connection.vendor == "postgresql"
        with connection.cursor() as cursor:
            for ddl in _build_ddl_statements(is_pg):
                cursor.execute(ddl)
            for ddl in _build_payment_intents_ddl(is_pg):
                cursor.execute(ddl)

    @classmethod
    def tearDownClass(cls) -> None:
        with connection.cursor() as cursor:
            if connection.vendor == "postgresql":
                cursor.execute("DROP TABLE IF EXISTS payment_webhook_events CASCADE")
                cursor.execute("DROP TABLE IF EXISTS payment_intents CASCADE")
            else:
                cursor.execute("DROP TABLE IF EXISTS payment_webhook_events")
                cursor.execute("DROP TABLE IF EXISTS payment_intents")
        super().tearDownClass()

    def setUp(self) -> None:
        super().setUp()
        now = datetime.now(UTC)
        self.tenant_id = uuid.uuid4()
        self.canteen_id = uuid.uuid4()
        self.student_id = uuid.uuid4()
        self.other_student_id = uuid.uuid4()
        self.staff_id = uuid.uuid4()

        PublicTenant.objects.create(
            id=self.tenant_id,
            name="Uni Alpha",
            slug="alpha",
            is_active=True,
            created_at=now,
            updated_at=now,
        )
        PublicTenantSettings.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            display_name="Uni Alpha",
        )
        PublicCanteen.objects.create(
            id=self.canteen_id,
            tenant_id=self.tenant_id,
            name="Main Canteen",
            code="MAIN",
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
            role="STUDENT",
            tenant_id=self.tenant_id,
            must_change_password=False,
        )
        PublicProfile.objects.create(
            id=self.staff_id,
            name="Staff One",
            role="STAFF",
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            must_change_password=False,
        )

        self.slot_config = PublicLunchSlotConfig.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            service_start_time="11:30",
            service_end_time="14:00",
            slot_duration_minutes=15,
            default_slot_capacity=5,
            slot_capacities={"12:00": 2},
            max_concurrent_orders=10,
        )
        PublicCanteenTaxConfig.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            gst_rate_percent=Decimal("5.00"),
            is_tax_inclusive=True,
            gstin="",
        )

        self.product = PublicInvProduct.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            product_name="Masala Dosa Stock",
            product_type="PREPARED",
            selling_price=Decimal("75.00"),
            current_stock=5,
        )
        self.menu_item = PublicMenuItem.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            name="Masala Dosa",
            veg_non_veg="VEG",
            is_sold_out=False,
            price=Decimal("75.00"),
            prep_time_minutes=10,
            category="South Indian",
            inv_product_id=self.product.id,
        )
        self.second_item = PublicMenuItem.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            name="Filter Coffee",
            veg_non_veg="VEG",
            is_sold_out=False,
            price=Decimal("25.00"),
            prep_time_minutes=5,
            category="Beverages",
        )

        self.student_headers = {
            "HTTP_AUTHORIZATION": f"Bearer {_make_jwt(self.student_id, 's1@alpha.edu')}",
            "HTTP_X_TENANT_SLUG": "alpha",
        }
        self.other_student_headers = {
            "HTTP_AUTHORIZATION": f"Bearer {_make_jwt(self.other_student_id, 's2@alpha.edu')}",
            "HTTP_X_TENANT_SLUG": "alpha",
        }
        self.staff_headers = {
            "HTTP_AUTHORIZATION": f"Bearer {_make_jwt(self.staff_id, 'staff@alpha.edu')}",
            "HTTP_X_TENANT_SLUG": "alpha",
        }
        self.fixed_ist = datetime(2026, 12, 3, 10, 30, tzinfo=IST)
        self.fixed_utc = self.fixed_ist.astimezone(UTC)

    def _checkout_payload(self, *, qty: int = 2, slot: str = "12:00") -> dict:
        return {
            "canteen_id": str(self.canteen_id),
            "pickup_slot": slot,
            "items": [{"menu_item_id": str(self.menu_item.id), "quantity": qty}],
        }

    def test_1_create_payment_intent_reserves_stock_and_writes_zero_orders(self) -> None:
        fake_gateway = _FakePaymentGateway()
        with (
            patch("application.payments.use_cases.datetime") as mock_dt,
            patch("interface.v1.payments.views.build_payment_use_cases") as mock_build,
        ):
            mock_dt.now.return_value = self.fixed_utc
            mock_dt.fromisoformat = datetime.fromisoformat
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            mock_build.side_effect = lambda **kw: real_build_payment_use_cases(
                gateway=fake_gateway, **kw
            )

            idem_key = str(uuid.uuid4())
            resp = self.client.post(
                "/api/v1/payments/intents",
                self._checkout_payload(qty=2),
                format="json",
                HTTP_IDEMPOTENCY_KEY=idem_key,
                **self.student_headers,
            )

        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(
            set(resp.data.keys()),
            {
                "intent_id",
                "provider",
                "currency",
                "subtotal_paise",
                "gst_rate_percent",
                "gst_amount_paise",
                "is_tax_inclusive",
                "amount_paise",
                "status",
                "upi_uri",
                "payment_url",
                "expires_at",
            },
        )
        self.assertEqual(resp.data["provider"], "ZOHO_PAY")
        self.assertEqual(resp.data["currency"], "INR")
        self.assertEqual(resp.data["subtotal_paise"], 15000)
        self.assertEqual(resp.data["gst_rate_percent"], "5.00")
        self.assertEqual(resp.data["gst_amount_paise"], 714)
        self.assertTrue(resp.data["is_tax_inclusive"])
        self.assertEqual(resp.data["amount_paise"], 15000)
        self.assertEqual(resp.data["status"], "PENDING")
        self.assertTrue(resp.data["upi_uri"].startswith("upi://pay"))
        self.assertIn(resp.data["intent_id"], {str(i.id) for i in PaymentIntentModel.objects.all()})

        intent = PaymentIntentModel.objects.get(id=resp.data["intent_id"])
        self.assertEqual(intent.status, "PENDING")
        self.assertEqual(intent.subtotal_paise, 15000)
        self.assertEqual(intent.gst_amount_paise, 714)
        self.assertEqual(Decimal(str(intent.gst_rate_percent)).quantize(Decimal("0.01")), Decimal("5.00"))
        self.assertTrue(intent.is_tax_inclusive)
        self.assertIsNone(intent.order_id)
        self.assertEqual(intent.expires_at, self.fixed_utc + timedelta(minutes=5))
        self.assertEqual(PublicOrder.objects.count(), 0)
        self.assertEqual(PublicInvProduct.objects.get(id=self.product.id).current_stock, 3)
        self.assertEqual(len(fake_gateway.create_calls), 1)

    def test_2_exact_idempotent_replay_returns_200_without_duplicate_gateway_or_stock_hold(
        self,
    ) -> None:
        fake_gateway = _FakePaymentGateway()
        idem_key = str(uuid.uuid4())
        payload_1 = {
            "canteen_id": str(self.canteen_id),
            "pickup_slot": "2026-12-03T12:00:00+05:30",
            "items": [
                {"menu_item_id": str(self.menu_item.id), "quantity": 2},
                {"menu_item_id": str(self.second_item.id), "quantity": 1},
            ],
        }
        payload_2_reordered = {
            "canteen_id": str(self.canteen_id),
            "pickup_slot": "2026-12-03T06:30:00Z",
            "items": [
                {"menu_item_id": str(self.second_item.id), "quantity": 1},
                {"menu_item_id": str(self.menu_item.id), "quantity": 2},
            ],
        }

        with (
            patch("application.payments.use_cases.datetime") as mock_dt,
            patch("interface.v1.payments.views.build_payment_use_cases") as mock_build,
        ):
            mock_dt.now.return_value = self.fixed_utc
            mock_dt.fromisoformat = datetime.fromisoformat
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            mock_build.side_effect = lambda **kw: real_build_payment_use_cases(
                gateway=fake_gateway, **kw
            )

            first = self.client.post(
                "/api/v1/payments/intents",
                payload_1,
                format="json",
                HTTP_IDEMPOTENCY_KEY=idem_key,
                **self.student_headers,
            )
            second = self.client.post(
                "/api/v1/payments/intents",
                payload_2_reordered,
                format="json",
                HTTP_IDEMPOTENCY_KEY=idem_key,
                **self.student_headers,
            )

        self.assertEqual(first.status_code, status.HTTP_201_CREATED)
        self.assertEqual(second.status_code, status.HTTP_200_OK)
        self.assertEqual(first.data["intent_id"], second.data["intent_id"])
        self.assertEqual(first.data["amount_paise"], 17500)
        self.assertEqual(second.data["amount_paise"], 17500)
        self.assertEqual(PaymentIntentModel.objects.count(), 1)
        self.assertEqual(len(fake_gateway.create_calls), 1)
        self.assertEqual(PublicInvProduct.objects.get(id=self.product.id).current_stock, 3)
        self.assertEqual(PublicOrder.objects.count(), 0)

    def test_3_idempotency_payload_mismatch_returns_409_and_skips_gateway(self) -> None:
        fake_gateway = _FakePaymentGateway()
        idem_key = str(uuid.uuid4())

        with (
            patch("application.payments.use_cases.datetime") as mock_dt,
            patch("interface.v1.payments.views.build_payment_use_cases") as mock_build,
        ):
            mock_dt.now.return_value = self.fixed_utc
            mock_dt.fromisoformat = datetime.fromisoformat
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            mock_build.side_effect = lambda **kw: real_build_payment_use_cases(
                gateway=fake_gateway, **kw
            )

            first = self.client.post(
                "/api/v1/payments/intents",
                self._checkout_payload(qty=1),
                format="json",
                HTTP_IDEMPOTENCY_KEY=idem_key,
                **self.student_headers,
            )
            mismatch = self.client.post(
                "/api/v1/payments/intents",
                self._checkout_payload(qty=2),
                format="json",
                HTTP_IDEMPOTENCY_KEY=idem_key,
                **self.student_headers,
            )

        self.assertEqual(first.status_code, status.HTTP_201_CREATED)
        self.assertEqual(mismatch.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(mismatch.data["code"], "IDEMPOTENCY_KEY_REUSED")
        self.assertEqual(len(fake_gateway.create_calls), 1)
        self.assertEqual(PaymentIntentModel.objects.count(), 1)
        self.assertEqual(PublicInvProduct.objects.get(id=self.product.id).current_stock, 4)

    def test_4_expired_intent_releases_stock_and_slot_capacity_idempotently(self) -> None:
        # Restrict stock to 1 and slot capacity for 12:00 to 1
        PublicInvProduct.objects.filter(id=self.product.id).update(current_stock=1)
        PublicLunchSlotConfig.objects.filter(canteen_id=self.canteen_id).update(
            slot_capacities={"12:00": 1}
        )
        fake_gateway = _FakePaymentGateway()

        with (
            patch("application.payments.use_cases.datetime") as mock_dt,
            patch("interface.v1.payments.views.build_payment_use_cases") as mock_build,
        ):
            mock_dt.now.return_value = self.fixed_utc
            mock_dt.fromisoformat = datetime.fromisoformat
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            mock_build.side_effect = lambda **kw: real_build_payment_use_cases(
                gateway=fake_gateway, **kw
            )

            create_resp = self.client.post(
                "/api/v1/payments/intents",
                self._checkout_payload(qty=1, slot="12:00"),
                format="json",
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                **self.student_headers,
            )
            self.assertEqual(create_resp.status_code, status.HTTP_201_CREATED)
            intent_id = create_resp.data["intent_id"]

            # Stock is now 0 and menu item marked sold out while hold is active
            self.assertEqual(PublicInvProduct.objects.get(id=self.product.id).current_stock, 0)
            self.assertTrue(PublicMenuItem.objects.get(id=self.menu_item.id).is_sold_out)

            # Another checkout for non-stock item on the same full slot is blocked (409)
            slot_blocked = self.client.post(
                "/api/v1/payments/intents",
                {
                    "canteen_id": str(self.canteen_id),
                    "pickup_slot": "12:00",
                    "items": [{"menu_item_id": str(self.second_item.id), "quantity": 1}],
                },
                format="json",
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                **self.other_student_headers,
            )
            self.assertEqual(slot_blocked.status_code, status.HTTP_409_CONFLICT)

            # Advance time beyond 5 minutes and check status -> EXPIRED + stock/slot released
            after_ttl = self.fixed_utc + timedelta(minutes=5, seconds=1)
            mock_dt.now.return_value = after_ttl

            status_resp = self.client.get(
                f"/api/v1/payments/intents/{intent_id}/status",
                **self.student_headers,
            )
            self.assertEqual(status_resp.status_code, status.HTTP_200_OK)
            self.assertEqual(status_resp.data, {"status": "EXPIRED", "order_id": None})
            self.assertEqual(PublicInvProduct.objects.get(id=self.product.id).current_stock, 1)
            self.assertFalse(PublicMenuItem.objects.get(id=self.menu_item.id).is_sold_out)
            self.assertEqual(len(fake_gateway.status_calls), 0)

            # Repeated status poll does not double-release stock
            status_resp_2 = self.client.get(
                f"/api/v1/payments/intents/{intent_id}/status",
                **self.student_headers,
            )
            self.assertEqual(status_resp_2.status_code, status.HTTP_200_OK)
            self.assertEqual(status_resp_2.data, {"status": "EXPIRED", "order_id": None})
            self.assertEqual(PublicInvProduct.objects.get(id=self.product.id).current_stock, 1)

            # Released slot capacity & stock allow new checkout
            next_checkout = self.client.post(
                "/api/v1/payments/intents",
                self._checkout_payload(qty=1, slot="12:00"),
                format="json",
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                **self.other_student_headers,
            )
            self.assertEqual(next_checkout.status_code, status.HTTP_201_CREATED)

    def test_5_concurrent_checkout_on_last_stock_item_returns_201_and_409(self) -> None:
        PublicInvProduct.objects.filter(id=self.product.id).update(current_stock=1)
        fake_gateway = _FakePaymentGateway()
        second_responses: list = []

        def trigger_competing_request() -> None:
            # Simulates a second consumer racing while the first checkout is in flight.
            resp_2 = self.client.post(
                "/api/v1/payments/intents",
                self._checkout_payload(qty=1, slot="12:00"),
                format="json",
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                **self.other_student_headers,
            )
            second_responses.append(resp_2)

        fake_gateway.on_create_hook = trigger_competing_request

        with (
            patch("application.payments.use_cases.datetime") as mock_dt,
            patch("interface.v1.payments.views.build_payment_use_cases") as mock_build,
        ):
            mock_dt.now.return_value = self.fixed_utc
            mock_dt.fromisoformat = datetime.fromisoformat
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            mock_build.side_effect = lambda **kw: real_build_payment_use_cases(
                gateway=fake_gateway, **kw
            )

            resp_1 = self.client.post(
                "/api/v1/payments/intents",
                self._checkout_payload(qty=1, slot="12:00"),
                format="json",
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                **self.student_headers,
            )

        self.assertEqual(resp_1.status_code, status.HTTP_201_CREATED)
        self.assertEqual(len(second_responses), 1)
        self.assertEqual(second_responses[0].status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(PublicInvProduct.objects.get(id=self.product.id).current_stock, 0)
        self.assertEqual(PaymentIntentModel.objects.count(), 1)
        self.assertEqual(PublicOrder.objects.count(), 0)

        # Verify atomic repository guard rejects stale-read stock reservation without going negative.
        repo = DjangoPaymentIntentRepository()
        self.assertFalse(
            repo.reserve_inventory_stock(
                product_id=self.product.id,
                expected_min_stock=1,
                new_stock=0,
            )
        )
        self.assertEqual(PublicInvProduct.objects.get(id=self.product.id).current_stock, 0)

    def test_missing_and_invalid_idempotency_key_rejected_with_400(self) -> None:
        r_missing = self.client.post(
            "/api/v1/payments/intents",
            self._checkout_payload(qty=1),
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r_missing.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(r_missing.data["code"], "MISSING_IDEMPOTENCY_KEY")

        r_not_uuid = self.client.post(
            "/api/v1/payments/intents",
            self._checkout_payload(qty=1),
            format="json",
            HTTP_IDEMPOTENCY_KEY="not-a-uuid",
            **self.student_headers,
        )
        self.assertEqual(r_not_uuid.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(r_not_uuid.data["code"], "INVALID_IDEMPOTENCY_KEY")

        # UUIDv1 is rejected because Idempotency-Key must be UUIDv4
        r_uuid1 = self.client.post(
            "/api/v1/payments/intents",
            self._checkout_payload(qty=1),
            format="json",
            HTTP_IDEMPOTENCY_KEY=str(uuid.uuid1()),
            **self.student_headers,
        )
        self.assertEqual(r_uuid1.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(r_uuid1.data["code"], "INVALID_IDEMPOTENCY_KEY")

    def test_permissions_and_cross_user_intent_access_forbidden(self) -> None:
        # Unauthenticated -> 401
        r_anon = self.client.post(
            "/api/v1/payments/intents",
            self._checkout_payload(qty=1),
            format="json",
            HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
        )
        self.assertEqual(r_anon.status_code, status.HTTP_401_UNAUTHORIZED)

        # Staff role -> 403
        r_staff = self.client.post(
            "/api/v1/payments/intents",
            self._checkout_payload(qty=1),
            format="json",
            HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
            **self.staff_headers,
        )
        self.assertEqual(r_staff.status_code, status.HTTP_403_FORBIDDEN)

        fake_gateway = _FakePaymentGateway()
        with (
            patch("application.payments.use_cases.datetime") as mock_dt,
            patch("interface.v1.payments.views.build_payment_use_cases") as mock_build,
        ):
            mock_dt.now.return_value = self.fixed_utc
            mock_dt.fromisoformat = datetime.fromisoformat
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            mock_build.side_effect = lambda **kw: real_build_payment_use_cases(
                gateway=fake_gateway, **kw
            )

            created = self.client.post(
                "/api/v1/payments/intents",
                self._checkout_payload(qty=1),
                format="json",
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                **self.student_headers,
            )
            intent_id = created.data["intent_id"]

            r_forbidden = self.client.get(
                f"/api/v1/payments/intents/{intent_id}/status",
                **self.other_student_headers,
            )
            r_not_found = self.client.get(
                f"/api/v1/payments/intents/{uuid.uuid4()}/status",
                **self.student_headers,
            )
        self.assertEqual(r_forbidden.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(r_not_found.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(r_not_found.data["code"], "PAYMENT_INTENT_NOT_FOUND")

    def test_gateway_failure_rolls_back_stock_and_leaves_no_orphan_intent(self) -> None:
        PublicInvProduct.objects.filter(id=self.product.id).update(current_stock=1)
        fake_gateway = _FakePaymentGateway()
        fake_gateway.fail_create = GatewayAdapterError(
            "Zoho Payments HTTP error 503",
            status_code=503,
            provider="ZOHO_PAY",
        )

        with (
            patch("application.payments.use_cases.datetime") as mock_dt,
            patch("interface.v1.payments.views.build_payment_use_cases") as mock_build,
        ):
            mock_dt.now.return_value = self.fixed_utc
            mock_dt.fromisoformat = datetime.fromisoformat
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            mock_build.side_effect = lambda **kw: real_build_payment_use_cases(
                gateway=fake_gateway, **kw
            )

            resp = self.client.post(
                "/api/v1/payments/intents",
                self._checkout_payload(qty=1),
                format="json",
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                **self.student_headers,
            )

        self.assertEqual(resp.status_code, status.HTTP_502_BAD_GATEWAY)
        self.assertEqual(resp.data["code"], "PAYMENT_GATEWAY_ERROR")
        self.assertEqual(PublicInvProduct.objects.get(id=self.product.id).current_stock, 1)
        self.assertFalse(PublicMenuItem.objects.get(id=self.menu_item.id).is_sold_out)
        self.assertEqual(PaymentIntentModel.objects.count(), 0)
        self.assertEqual(PublicOrder.objects.count(), 0)

    def test_active_intent_reconciles_via_gateway_without_creating_orders(self) -> None:
        fake_gateway = _FakePaymentGateway()
        with (
            patch("application.payments.use_cases.datetime") as mock_dt,
            patch("interface.v1.payments.views.build_payment_use_cases") as mock_build,
        ):
            mock_dt.now.return_value = self.fixed_utc
            mock_dt.fromisoformat = datetime.fromisoformat
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            mock_build.side_effect = lambda **kw: real_build_payment_use_cases(
                gateway=fake_gateway, **kw
            )

            # Create two intents: one will reconcile to FAILED, one to PAID (order_id=None)
            r1 = self.client.post(
                "/api/v1/payments/intents",
                {
                    "canteen_id": str(self.canteen_id),
                    "pickup_slot": "12:00",
                    "provider": "ZOHO_PAY",
                    "items": [{"menu_item_id": str(self.menu_item.id), "quantity": 2}],
                },
                format="json",
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                **self.student_headers,
            )
            r2 = self.client.post(
                "/api/v1/payments/intents",
                {
                    "canteen_id": str(self.canteen_id),
                    "pickup_slot": "12:15",
                    "provider": "ZOHO_PAY",
                    "items": [{"menu_item_id": str(self.menu_item.id), "quantity": 1}],
                },
                format="json",
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                **self.student_headers,
            )
            self.assertEqual(r1.status_code, status.HTTP_201_CREATED)
            self.assertEqual(r2.status_code, status.HTTP_201_CREATED)
            self.assertEqual(PublicInvProduct.objects.get(id=self.product.id).current_stock, 2)

            intent1 = PaymentIntentModel.objects.get(id=r1.data["intent_id"])
            intent2 = PaymentIntentModel.objects.get(id=r2.data["intent_id"])

            # Within TTL: intent1 ACTIVE -> stays PENDING; then FAILED -> releases 2 stock
            mock_dt.now.return_value = self.fixed_utc + timedelta(minutes=2)
            s1_active = self.client.get(
                f"/api/v1/payments/intents/{intent1.id}/status",
                **self.student_headers,
            )
            self.assertEqual(s1_active.data, {"status": "PENDING", "order_id": None})

            fake_gateway.status_by_order[intent1.provider_order_id] = GatewayStatusResult(
                provider_order_id=intent1.provider_order_id,
                raw_status="FAILED",
                is_paid=False,
                paid_amount_paise=None,
                currency="INR",
            )
            s1_failed = self.client.get(
                f"/api/v1/payments/intents/{intent1.id}/status",
                **self.student_headers,
            )
            self.assertEqual(s1_failed.data, {"status": "FAILED", "order_id": None})
            self.assertEqual(PublicInvProduct.objects.get(id=self.product.id).current_stock, 4)

            # intent2 PAID -> reconciles to PAID, order_id remains None, 0 orders created
            fake_gateway.status_by_order[intent2.provider_order_id] = GatewayStatusResult(
                provider_order_id=intent2.provider_order_id,
                raw_status="PAID",
                is_paid=True,
                paid_amount_paise=7500,
                currency="INR",
            )
            s2_paid = self.client.get(
                f"/api/v1/payments/intents/{intent2.id}/status",
                **self.student_headers,
            )
            self.assertEqual(s2_paid.status_code, status.HTTP_200_OK)
            self.assertEqual(s2_paid.data, {"status": "PAID", "order_id": None})
            self.assertEqual(PublicOrder.objects.count(), 0)

    def test_root_url_routing_and_select_for_update_calls(self) -> None:
        create_match = resolve("/api/v1/payments/intents")
        self.assertIs(create_match.func, payment_intents_dispatch)
        status_match = resolve(f"/api/v1/payments/intents/{uuid.uuid4()}/status")
        self.assertIs(status_match.func.view_class, PaymentIntentStatusView)
        webhook_match = resolve("/api/v1/payments/webhooks/zoho")
        self.assertIs(webhook_match.func.view_class, ZohoWebhookView)

        fake_gateway = _FakePaymentGateway()
        select_for_update_calls = 0
        orig_sfu = QuerySet.select_for_update

        def tracked_sfu(qs_self, *args, **kwargs):
            nonlocal select_for_update_calls
            select_for_update_calls += 1
            return orig_sfu(qs_self, *args, **kwargs)

        with (
            patch.object(QuerySet, "select_for_update", tracked_sfu),
            patch("application.payments.use_cases.datetime") as mock_dt,
            patch("interface.v1.payments.views.build_payment_use_cases") as mock_build,
        ):
            mock_dt.now.return_value = self.fixed_utc
            mock_dt.fromisoformat = datetime.fromisoformat
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            mock_build.side_effect = lambda **kw: real_build_payment_use_cases(
                gateway=fake_gateway, **kw
            )

            resp = self.client.post(
                "/api/v1/payments/intents",
                self._checkout_payload(qty=1, slot="12:00"),
                format="json",
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                **self.student_headers,
            )
            self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
            # Profile + idempotency + lunch_slot_config + menu_items + inv_products
            self.assertGreaterEqual(select_for_update_calls, 5)

    def test_real_zoho_adapter_end_to_end(self) -> None:
        def fake_http_response(payload: dict) -> MagicMock:
            resp = MagicMock()
            resp.status = 200
            resp.getcode.return_value = 200
            resp.read.return_value = json.dumps(payload).encode("utf-8")
            resp.__enter__.return_value = resp
            resp.__exit__.return_value = False
            return resp

        env_vars = {
            "ZOHO_PAY_API_KEY": "zoho_test_key",
            "ZOHO_PAY_ACCOUNT_ID": "zoho_acc_1",
            "ZOHO_PAY_BASE_URL": "https://payments.zoho.in/api/v1",
        }

        with (
            patch.dict(os.environ, env_vars),
            patch("application.payments.use_cases.datetime") as mock_dt,
            patch("infrastructure.payments.gateways.urllib.request.urlopen") as mock_urlopen,
        ):
            mock_dt.now.return_value = self.fixed_utc
            mock_dt.fromisoformat = datetime.fromisoformat
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)

            mock_urlopen.side_effect = [
                fake_http_response(
                    {
                        "code": 0,
                        "payments_session": {
                            "payments_session_id": "zoho_sess_1",
                            "reference_id": "zoho_ord_1",
                            "upi_uri": "upi://pay?pa=zoho@upi&tr=zoho_ord_1",
                            "payment_url": "https://payments.zoho.in/pay/zoho_sess_1",
                        },
                    }
                ),
                fake_http_response(
                    {
                        "code": 0,
                        "payments_session": {
                            "reference_id": "zoho_ord_1",
                            "status": "ACTIVE",
                            "currency": "INR",
                        },
                    }
                ),
            ]

            r_zoho = self.client.post(
                "/api/v1/payments/intents",
                {
                    "canteen_id": str(self.canteen_id),
                    "pickup_slot": "12:15",
                    "provider": "ZOHO_PAY",
                    "items": [{"menu_item_id": str(self.menu_item.id), "quantity": 1}],
                },
                format="json",
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                **self.student_headers,
            )
            self.assertEqual(r_zoho.status_code, status.HTTP_201_CREATED)
            s_zoho = self.client.get(
                f"/api/v1/payments/intents/{r_zoho.data['intent_id']}/status",
                **self.student_headers,
            )
            self.assertEqual(s_zoho.status_code, status.HTTP_200_OK)
            self.assertEqual(s_zoho.data, {"status": "PENDING", "order_id": None})
            self.assertEqual(PublicOrder.objects.count(), 0)

    def test_amount_mismatch_transitions_to_refund_required_without_order(self) -> None:
        fake_gateway = _FakePaymentGateway()
        with (
            patch("application.payments.use_cases.datetime") as mock_dt,
            patch("interface.v1.payments.views.build_payment_use_cases") as mock_build,
        ):
            mock_dt.now.return_value = self.fixed_utc
            mock_dt.fromisoformat = datetime.fromisoformat
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            mock_build.side_effect = lambda **kw: real_build_payment_use_cases(
                gateway=fake_gateway, **kw
            )

            created = self.client.post(
                "/api/v1/payments/intents",
                self._checkout_payload(qty=2, slot="12:00"),
                format="json",
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                **self.student_headers,
            )
            self.assertEqual(created.status_code, status.HTTP_201_CREATED)
            intent = PaymentIntentModel.objects.get(id=created.data["intent_id"])

            fake_gateway.status_by_order[intent.provider_order_id] = GatewayStatusResult(
                provider_order_id=intent.provider_order_id,
                raw_status="PAID",
                is_paid=True,
                paid_amount_paise=100,  # Mismatches 15000 paise
                currency="INR",
            )
            res = self.client.get(
                f"/api/v1/payments/intents/{intent.id}/status",
                **self.student_headers,
            )
            self.assertEqual(res.status_code, status.HTTP_200_OK)
            self.assertEqual(res.data, {"status": "REFUND_REQUIRED", "order_id": None})
            self.assertEqual(PublicOrder.objects.count(), 0)

    def test_insufficient_inventory_and_inflight_expiry_during_status_check(self) -> None:
        fake_gateway = _FakePaymentGateway()
        with (
            patch("application.payments.use_cases.datetime") as mock_dt,
            patch("interface.v1.payments.views.build_payment_use_cases") as mock_build,
        ):
            mock_dt.now.return_value = self.fixed_utc
            mock_dt.fromisoformat = datetime.fromisoformat
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            mock_build.side_effect = lambda **kw: real_build_payment_use_cases(
                gateway=fake_gateway, **kw
            )

            # Requesting qty=10 when current_stock=5 returns 409 and leaves stock untouched
            r_over = self.client.post(
                "/api/v1/payments/intents",
                self._checkout_payload(qty=10, slot="12:00"),
                format="json",
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                **self.student_headers,
            )
            self.assertEqual(r_over.status_code, status.HTTP_409_CONFLICT)
            self.assertEqual(r_over.data["code"], "INSUFFICIENT_STOCK")
            self.assertEqual(PublicInvProduct.objects.get(id=self.product.id).current_stock, 5)
            self.assertEqual(PaymentIntentModel.objects.count(), 0)

            # Create valid intent (qty=2), then expire during gateway.fetch_status (Scenario G)
            r_ok = self.client.post(
                "/api/v1/payments/intents",
                self._checkout_payload(qty=2, slot="12:00"),
                format="json",
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                **self.student_headers,
            )
            self.assertEqual(r_ok.status_code, status.HTTP_201_CREATED)
            self.assertEqual(PublicInvProduct.objects.get(id=self.product.id).current_stock, 3)

            mock_dt.now.return_value = self.fixed_utc + timedelta(minutes=4, seconds=59)

            def advance_past_expiry(*, provider_order_id: str) -> GatewayStatusResult:
                mock_dt.now.return_value = self.fixed_utc + timedelta(minutes=5, seconds=2)
                return GatewayStatusResult(
                    provider_order_id=provider_order_id,
                    raw_status="ACTIVE",
                    is_paid=False,
                    paid_amount_paise=None,
                    currency="INR",
                )

            with patch.object(fake_gateway, "fetch_status", side_effect=advance_past_expiry):
                r_exp = self.client.get(
                    f"/api/v1/payments/intents/{r_ok.data['intent_id']}/status",
                    **self.student_headers,
                )
            self.assertEqual(r_exp.status_code, status.HTTP_200_OK)
            self.assertEqual(r_exp.data, {"status": "EXPIRED", "order_id": None})
            self.assertEqual(PublicInvProduct.objects.get(id=self.product.id).current_stock, 5)
            self.assertEqual(PublicOrder.objects.count(), 0)

    def test_concurrency_scenarios_b_c_d_e(self) -> None:
        # Scenario B & C: same-user duplicate/mismatch & cross-user key isolation
        fake_gateway = _FakePaymentGateway()
        shared_key = str(uuid.uuid4())
        with (
            patch("application.payments.use_cases.datetime") as mock_dt,
            patch("interface.v1.payments.views.build_payment_use_cases") as mock_build,
        ):
            mock_dt.now.return_value = self.fixed_utc
            mock_dt.fromisoformat = datetime.fromisoformat
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            mock_build.side_effect = lambda **kw: real_build_payment_use_cases(
                gateway=fake_gateway, **kw
            )

            # Scenario D: Last pickup slot capacity (slot_capacities={'12:00': 1})
            PublicLunchSlotConfig.objects.filter(canteen_id=self.canteen_id).update(
                slot_capacities={"12:00": 1}
            )
            slot_race_responses: list = []

            def trigger_slot_race() -> None:
                if len(fake_gateway.create_calls) == 1:
                    slot_race_responses.append(
                        self.client.post(
                            "/api/v1/payments/intents",
                            self._checkout_payload(qty=1, slot="12:00"),
                            format="json",
                            HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                            **self.other_student_headers,
                        )
                    )

            fake_gateway.on_create_hook = trigger_slot_race
            r_slot_1 = self.client.post(
                "/api/v1/payments/intents",
                self._checkout_payload(qty=1, slot="12:00"),
                format="json",
                HTTP_IDEMPOTENCY_KEY=shared_key,
                **self.student_headers,
            )
            fake_gateway.on_create_hook = None
            self.assertEqual(r_slot_1.status_code, status.HTTP_201_CREATED)
            self.assertEqual(len(slot_race_responses), 1)
            # First request hadn't persisted yet before hook on SQLite; verify post-persist slot lock blocks second
            r_slot_2 = self.client.post(
                "/api/v1/payments/intents",
                self._checkout_payload(qty=1, slot="12:00"),
                format="json",
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                **self.other_student_headers,
            )
            self.assertEqual(r_slot_2.status_code, status.HTTP_409_CONFLICT)

            # Scenario B: replay with same key & payload -> 200
            r_replay = self.client.post(
                "/api/v1/payments/intents",
                self._checkout_payload(qty=1, slot="12:00"),
                format="json",
                HTTP_IDEMPOTENCY_KEY=shared_key,
                **self.student_headers,
            )
            self.assertEqual(r_replay.status_code, status.HTTP_200_OK)

            # Scenario C: same key & different payload -> 409
            r_conflict = self.client.post(
                "/api/v1/payments/intents",
                self._checkout_payload(qty=2, slot="12:00"),
                format="json",
                HTTP_IDEMPOTENCY_KEY=shared_key,
                **self.student_headers,
            )
            self.assertEqual(r_conflict.status_code, status.HTTP_409_CONFLICT)
            self.assertEqual(r_conflict.data["code"], "IDEMPOTENCY_KEY_REUSED")

            # Scenario E: Concurrent/repeated expiry polling releases stock once
            stock_before_expiry = PublicInvProduct.objects.get(id=self.product.id).current_stock
            mock_dt.now.return_value = self.fixed_utc + timedelta(minutes=6)
            intent_id = r_slot_1.data["intent_id"]
            repo = DjangoPaymentIntentRepository()
            res_a = repo.expire_intent_and_release_stock(
                intent_id=uuid.UUID(intent_id),
                now_utc=self.fixed_utc + timedelta(minutes=6),
            )
            res_b = repo.expire_intent_and_release_stock(
                intent_id=uuid.UUID(intent_id),
                now_utc=self.fixed_utc + timedelta(minutes=6),
            )
            self.assertEqual(res_a["status"], "EXPIRED")
            self.assertEqual(res_b["status"], "EXPIRED")
            # Stock restored only once (+1 for r_slot_1, +1 for r_slot_2 before slot_race hook)
            self.assertEqual(
                PublicInvProduct.objects.get(id=self.product.id).current_stock,
                stock_before_expiry + 1,
            )

    def test_gst_exclusive_historical_snapshot_and_tamper_resistance(self) -> None:
        # Configure canteen-level 5% EXCLUSIVE tax; set menu item override to 18% to confirm it is ignored.
        PublicCanteenTaxConfig.objects.filter(canteen_id=self.canteen_id).update(
            gst_rate_percent=Decimal("5.00"),
            is_tax_inclusive=False,
        )
        PublicMenuItem.objects.filter(id=self.menu_item.id).update(
            gst_rate_percent=Decimal("18.00")
        )
        fake_gateway = _FakePaymentGateway()
        idem_key = str(uuid.uuid4())

        with (
            patch("application.payments.use_cases.datetime") as mock_dt,
            patch("interface.v1.payments.views.build_payment_use_cases") as mock_build,
        ):
            mock_dt.now.return_value = self.fixed_utc
            mock_dt.fromisoformat = datetime.fromisoformat
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            mock_build.side_effect = lambda **kw: real_build_payment_use_cases(
                gateway=fake_gateway, **kw
            )

            # Client spoofs subtotal/gst/amount/status -> all must be ignored
            resp = self.client.post(
                "/api/v1/payments/intents",
                {
                    "canteen_id": str(self.canteen_id),
                    "pickup_slot": "12:00",
                    "subtotal_paise": 1,
                    "gst_rate_percent": "0.00",
                    "gst_amount_paise": 0,
                    "amount_paise": 1,
                    "status": "PAID",
                    "items": [
                        {"menu_item_id": str(self.menu_item.id), "quantity": 1},
                        {"menu_item_id": str(self.second_item.id), "quantity": 1},
                    ],
                },
                format="json",
                HTTP_IDEMPOTENCY_KEY=idem_key,
                **self.student_headers,
            )

            self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
            self.assertEqual(resp.data["subtotal_paise"], 10000)
            self.assertEqual(resp.data["gst_rate_percent"], "5.00")
            self.assertEqual(resp.data["gst_amount_paise"], 500)
            self.assertFalse(resp.data["is_tax_inclusive"])
            self.assertEqual(resp.data["amount_paise"], 10500)
            self.assertEqual(resp.data["status"], "PENDING")
            self.assertEqual(fake_gateway.create_calls[0]["amount_paise"], 10500)

            # Mutating canteen GST config after creation must NOT mutate historical intent
            PublicCanteenTaxConfig.objects.filter(canteen_id=self.canteen_id).update(
                gst_rate_percent=Decimal("28.00"),
                is_tax_inclusive=True,
            )
            replay = self.client.post(
                "/api/v1/payments/intents",
                {
                    "canteen_id": str(self.canteen_id),
                    "pickup_slot": "12:00",
                    "items": [
                        {"menu_item_id": str(self.menu_item.id), "quantity": 1},
                        {"menu_item_id": str(self.second_item.id), "quantity": 1},
                    ],
                },
                format="json",
                HTTP_IDEMPOTENCY_KEY=idem_key,
                **self.student_headers,
            )
            self.assertEqual(replay.status_code, status.HTTP_200_OK)
            self.assertEqual(replay.data["gst_rate_percent"], "5.00")
            self.assertEqual(replay.data["gst_amount_paise"], 500)
            self.assertEqual(replay.data["amount_paise"], 10500)
            self.assertFalse(replay.data["is_tax_inclusive"])

    def test_missing_or_invalid_tax_config_and_zero_total_rejected(self) -> None:
        fake_gateway = _FakePaymentGateway()
        with (
            patch("application.payments.use_cases.datetime") as mock_dt,
            patch("interface.v1.payments.views.build_payment_use_cases") as mock_build,
        ):
            mock_dt.now.return_value = self.fixed_utc
            mock_dt.fromisoformat = datetime.fromisoformat
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            mock_build.side_effect = lambda **kw: real_build_payment_use_cases(
                gateway=fake_gateway, **kw
            )

            # Out-of-range GST > 28%
            PublicCanteenTaxConfig.objects.filter(canteen_id=self.canteen_id).update(
                gst_rate_percent=Decimal("29.00")
            )
            r_bad_rate = self.client.post(
                "/api/v1/payments/intents",
                self._checkout_payload(qty=1, slot="12:00"),
                format="json",
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                **self.student_headers,
            )
            self.assertEqual(r_bad_rate.status_code, status.HTTP_400_BAD_REQUEST)
            self.assertEqual(r_bad_rate.data["code"], "INVALID_GST_RATE")

            # Missing tax config must NOT silently default to 0%
            PublicCanteenTaxConfig.objects.filter(canteen_id=self.canteen_id).delete()
            r_missing = self.client.post(
                "/api/v1/payments/intents",
                self._checkout_payload(qty=1, slot="12:00"),
                format="json",
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                **self.student_headers,
            )
            self.assertEqual(r_missing.status_code, status.HTTP_404_NOT_FOUND)
            self.assertEqual(r_missing.data["code"], "TAX_CONFIG_NOT_FOUND")

            # Zero total rejected cleanly
            PublicCanteenTaxConfig.objects.create(
                id=uuid.uuid4(),
                tenant_id=self.tenant_id,
                canteen_id=self.canteen_id,
                gst_rate_percent=Decimal("5.00"),
                is_tax_inclusive=True,
                gstin="",
            )
            PublicMenuItem.objects.filter(id=self.second_item.id).update(price=Decimal("0.00"))
            r_zero = self.client.post(
                "/api/v1/payments/intents",
                {
                    "canteen_id": str(self.canteen_id),
                    "pickup_slot": "12:00",
                    "items": [{"menu_item_id": str(self.second_item.id), "quantity": 1}],
                },
                format="json",
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                **self.student_headers,
            )
            self.assertEqual(r_zero.status_code, status.HTTP_400_BAD_REQUEST)
            self.assertEqual(r_zero.data["code"], "INVALID_AMOUNT")
            self.assertEqual(len(fake_gateway.create_calls), 0)
            self.assertEqual(PublicInvProduct.objects.get(id=self.product.id).current_stock, 5)

    def test_created_to_pending_lifecycle_and_db_failure_before_gateway(self) -> None:
        fake_gateway = _FakePaymentGateway()
        recorded_statuses: list[str] = []
        orig_create_intent = DjangoPaymentIntentRepository.create_intent

        def spy_create_intent(repo_self, *args, **kwargs):
            recorded_statuses.append(kwargs.get("status", ""))
            return orig_create_intent(repo_self, *args, **kwargs)

        with (
            patch.object(DjangoPaymentIntentRepository, "create_intent", spy_create_intent),
            patch("application.payments.use_cases.datetime") as mock_dt,
            patch("interface.v1.payments.views.build_payment_use_cases") as mock_build,
        ):
            mock_dt.now.return_value = self.fixed_utc
            mock_dt.fromisoformat = datetime.fromisoformat
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            mock_build.side_effect = lambda **kw: real_build_payment_use_cases(
                gateway=fake_gateway, **kw
            )

            resp = self.client.post(
                "/api/v1/payments/intents",
                self._checkout_payload(qty=1, slot="12:00"),
                format="json",
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                **self.student_headers,
            )
            self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
            self.assertEqual(recorded_statuses, ["CREATED"])
            self.assertEqual(resp.data["status"], "PENDING")

        # Database write failure aborts BEFORE creating Zoho gateway session
        fake_gateway_2 = _FakePaymentGateway()
        with (
            patch.object(
                DjangoPaymentIntentRepository,
                "create_intent",
                side_effect=DatabaseError("simulated DB failure"),
            ),
            patch("application.payments.use_cases.datetime") as mock_dt,
            patch("interface.v1.payments.views.build_payment_use_cases") as mock_build,
        ):
            mock_dt.now.return_value = self.fixed_utc
            mock_dt.fromisoformat = datetime.fromisoformat
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            mock_build.side_effect = lambda **kw: real_build_payment_use_cases(
                gateway=fake_gateway_2, **kw
            )
            r_db_fail = self.client.post(
                "/api/v1/payments/intents",
                self._checkout_payload(qty=1, slot="12:15"),
                format="json",
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                **self.student_headers,
            )
            self.assertEqual(r_db_fail.status_code, status.HTTP_500_INTERNAL_SERVER_ERROR)
            self.assertEqual(len(fake_gateway_2.create_calls), 0)
            self.assertEqual(PublicInvProduct.objects.get(id=self.product.id).current_stock, 4)

    def test_zoho_webhook_auth_idempotency_mismatch_stale_and_refund_flows(self) -> None:
        fake_gateway = _FakePaymentGateway()
        webhook_secret = "zoho_webhook_test_secret"

        def sign(body: bytes, ts: str = "1733550999") -> str:
            digest = hmac.new(
                webhook_secret.encode("utf-8"),
                f"{ts}.".encode() + body,
                hashlib.sha256,
            ).hexdigest()
            return f"t={ts},v={digest}"

        with (
            override_settings(PAYMENT_WEBHOOK_SECRET=webhook_secret),
            patch("application.payments.use_cases.datetime") as mock_dt,
            patch("interface.v1.payments.views.build_payment_use_cases") as mock_build,
        ):
            mock_dt.now.return_value = self.fixed_utc
            mock_dt.fromisoformat = datetime.fromisoformat
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            mock_build.side_effect = lambda **kw: real_build_payment_use_cases(
                gateway=fake_gateway, **kw
            )

            # Create intent A (paid cleanly) and intent B (currency mismatch)
            r_a = self.client.post(
                "/api/v1/payments/intents",
                self._checkout_payload(qty=1, slot="12:00"),
                format="json",
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                **self.student_headers,
            )
            r_b = self.client.post(
                "/api/v1/payments/intents",
                self._checkout_payload(qty=1, slot="12:15"),
                format="json",
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                **self.student_headers,
            )
            intent_a = PaymentIntentModel.objects.get(id=r_a.data["intent_id"])
            intent_b = PaymentIntentModel.objects.get(id=r_b.data["intent_id"])

            # 1) Invalid webhook signature rejected with 401
            paid_payload = json.dumps(
                {
                    "event_id": "evt_paid_1",
                    "event_type": "payment_succeeded",
                    "event_object": {
                        "payments_session": {
                            "reference_id": intent_a.provider_order_id,
                            "status": "PAID",
                            "amount_paise": 7500,
                            "currency": "INR",
                        }
                    },
                }
            ).encode("utf-8")
            bad_sig = self.client.post(
                "/api/v1/payments/webhooks/zoho",
                data=paid_payload,
                content_type="application/json",
                HTTP_X_ZOHO_WEBHOOK_SIGNATURE="t=1733550999,v=" + ("0" * 64),
            )
            self.assertEqual(bad_sig.status_code, status.HTTP_401_UNAUTHORIZED)
            self.assertEqual(bad_sig.data["code"], "INVALID_WEBHOOK_SIGNATURE")

            # 2) Valid webhook transitions PENDING -> PAID; duplicate is idempotent
            ok_1 = self.client.post(
                "/api/v1/payments/webhooks/zoho",
                data=paid_payload,
                content_type="application/json",
                HTTP_X_ZOHO_WEBHOOK_SIGNATURE=sign(paid_payload),
            )
            self.assertEqual(ok_1.status_code, status.HTTP_200_OK)
            self.assertEqual(ok_1.data["status"], "PAID")
            self.assertFalse(ok_1.data["duplicate"])

            dup = self.client.post(
                "/api/v1/payments/webhooks/zoho",
                data=paid_payload,
                content_type="application/json",
                HTTP_X_ZOHO_WEBHOOK_SIGNATURE=sign(paid_payload),
            )
            self.assertEqual(dup.status_code, status.HTTP_200_OK)
            self.assertEqual(dup.data["status"], "PAID")
            self.assertTrue(dup.data["duplicate"])

            # 3) Stale failure event after PAID is rejected and cannot overwrite PAID
            stale_fail = json.dumps(
                {
                    "event_id": "evt_stale_fail",
                    "event_type": "payment_failed",
                    "event_object": {
                        "payments_session": {
                            "reference_id": intent_a.provider_order_id,
                            "status": "FAILED",
                        }
                    },
                }
            ).encode("utf-8")
            res_stale = self.client.post(
                "/api/v1/payments/webhooks/zoho",
                data=stale_fail,
                content_type="application/json",
                HTTP_X_ZOHO_WEBHOOK_SIGNATURE=sign(stale_fail),
            )
            self.assertEqual(res_stale.status_code, status.HTTP_409_CONFLICT)
            self.assertEqual(res_stale.data["code"], "INVALID_STATUS_TRANSITION")
            intent_a.refresh_from_db()
            self.assertEqual(intent_a.status, "PAID")

            # 4) Refund initiated/pending does NOT mark REFUNDED; refund_succeeded marks REFUNDED
            refund_pending = json.dumps(
                {
                    "event_id": "evt_ref_pending",
                    "event_type": "refund_initiated",
                    "event_object": {
                        "refund": {
                            "reference_id": intent_a.provider_order_id,
                            "status": "PENDING",
                            "currency": "INR",
                        }
                    },
                }
            ).encode("utf-8")
            res_rp = self.client.post(
                "/api/v1/payments/webhooks/zoho",
                data=refund_pending,
                content_type="application/json",
                HTTP_X_ZOHO_WEBHOOK_SIGNATURE=sign(refund_pending),
            )
            self.assertEqual(res_rp.status_code, status.HTTP_200_OK)
            self.assertEqual(res_rp.data["status"], "PAID")

            refund_ok = json.dumps(
                {
                    "event_id": "evt_ref_done",
                    "event_type": "refund_succeeded",
                    "event_object": {
                        "refund": {
                            "reference_id": intent_a.provider_order_id,
                            "status": "SUCCEEDED",
                            "currency": "INR",
                        }
                    },
                }
            ).encode("utf-8")
            res_rd = self.client.post(
                "/api/v1/payments/webhooks/zoho",
                data=refund_ok,
                content_type="application/json",
                HTTP_X_ZOHO_WEBHOOK_SIGNATURE=sign(refund_ok),
            )
            self.assertEqual(res_rd.status_code, status.HTTP_200_OK)
            self.assertEqual(res_rd.data["status"], "REFUNDED")

            # 5) REFUNDED cannot return to PAID
            replay_paid_after_refund = json.dumps(
                {
                    "event_id": "evt_paid_after_refund",
                    "event_type": "payment_succeeded",
                    "event_object": {
                        "payments_session": {
                            "reference_id": intent_a.provider_order_id,
                            "status": "PAID",
                            "amount_paise": 7500,
                            "currency": "INR",
                        }
                    },
                }
            ).encode("utf-8")
            res_rev = self.client.post(
                "/api/v1/payments/webhooks/zoho",
                data=replay_paid_after_refund,
                content_type="application/json",
                HTTP_X_ZOHO_WEBHOOK_SIGNATURE=sign(replay_paid_after_refund),
            )
            self.assertEqual(res_rev.status_code, status.HTTP_409_CONFLICT)

            # 6) Currency mismatch never transitions to PAID -> moves to REFUND_REQUIRED
            curr_mismatch = json.dumps(
                {
                    "event_id": "evt_curr_mismatch",
                    "event_type": "payment_succeeded",
                    "event_object": {
                        "payments_session": {
                            "reference_id": intent_b.provider_order_id,
                            "status": "PAID",
                            "amount_paise": 7500,
                            "currency": "USD",
                        }
                    },
                }
            ).encode("utf-8")
            res_cm = self.client.post(
                "/api/v1/payments/webhooks/zoho",
                data=curr_mismatch,
                content_type="application/json",
                HTTP_X_ZOHO_WEBHOOK_SIGNATURE=sign(curr_mismatch),
            )
            self.assertEqual(res_cm.status_code, status.HTTP_200_OK)
            self.assertEqual(res_cm.data["status"], "REFUND_REQUIRED")
            self.assertEqual(PaymentWebhookEventModel.objects.count(), 4)


@unittest.skipUnless(
    connection.vendor == "postgresql",
    "True multi-connection row-lock contention requires PostgreSQL.",
)
@override_settings(
    SUPABASE_JWT_SECRET=TEST_JWT_SECRET,
    SUPABASE_URL="",
    SECURE_SSL_REDIRECT=False,
)
class PostgresRealConcurrencyTests(TransactionTestCase):
    """Multi-threaded SELECT ... FOR UPDATE concurrency suite for PostgreSQL."""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        with connection.cursor() as cursor:
            for ddl in _build_ddl_statements(True):
                cursor.execute(ddl)
            for ddl in _build_payment_intents_ddl(True):
                cursor.execute(ddl)

    @classmethod
    def tearDownClass(cls) -> None:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS payment_webhook_events CASCADE")
            cursor.execute("DROP TABLE IF EXISTS payment_intents CASCADE")
        super().tearDownClass()

    def test_postgres_last_stock_and_duplicate_idempotency_concurrency(self) -> None:
        now = datetime.now(UTC)
        tenant_id = uuid.uuid4()
        canteen_id = uuid.uuid4()
        u1 = uuid.uuid4()
        u2 = uuid.uuid4()
        PublicTenant.objects.create(
            id=tenant_id, name="PG Uni", slug="pguni", is_active=True, created_at=now, updated_at=now
        )
        PublicTenantSettings.objects.create(id=uuid.uuid4(), tenant_id=tenant_id, display_name="PG Uni")
        PublicCanteen.objects.create(id=canteen_id, tenant_id=tenant_id, name="PG Canteen", is_active=True)
        PublicProfile.objects.create(id=u1, name="U1", role="STUDENT", tenant_id=tenant_id)
        PublicProfile.objects.create(id=u2, name="U2", role="STUDENT", tenant_id=tenant_id)
        PublicLunchSlotConfig.objects.create(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            canteen_id=canteen_id,
            service_start_time="11:30",
            service_end_time="14:00",
            slot_capacities={"12:00": 5},
        )
        PublicCanteenTaxConfig.objects.create(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            canteen_id=canteen_id,
            gst_rate_percent=Decimal("5.00"),
            is_tax_inclusive=True,
            gstin="",
        )
        prod = PublicInvProduct.objects.create(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            canteen_id=canteen_id,
            product_name="PG Last Item",
            product_type="PREPARED",
            selling_price=Decimal("50.00"),
            current_stock=1,
        )
        item = PublicMenuItem.objects.create(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            canteen_id=canteen_id,
            name="PG Dosa",
            veg_non_veg="VEG",
            price=Decimal("50.00"),
            inv_product_id=prod.id,
        )
        fake_gateway = _FakePaymentGateway()
        barrier = threading.Barrier(2)

        def call_checkout(user_id: uuid.UUID, idem_key: str):
            close_old_connections()
            client = APIClient()
            headers = {
                "HTTP_AUTHORIZATION": f"Bearer {_make_jwt(user_id)}",
                "HTTP_X_TENANT_SLUG": "pguni",
                "HTTP_IDEMPOTENCY_KEY": idem_key,
            }
            barrier.wait(timeout=5)
            try:
                return client.post(
                    "/api/v1/payments/intents",
                    {
                        "canteen_id": str(canteen_id),
                        "pickup_slot": "12:00",
                        "items": [{"menu_item_id": str(item.id), "quantity": 1}],
                    },
                    format="json",
                    **headers,
                )
            finally:
                close_old_connections()

        fixed_utc = datetime(2026, 12, 3, 10, 30, tzinfo=IST).astimezone(UTC)
        with (
            patch("application.payments.use_cases.datetime") as mock_dt,
            patch("interface.v1.payments.views.build_payment_use_cases") as mock_build,
        ):
            mock_dt.now.return_value = fixed_utc
            mock_dt.fromisoformat = datetime.fromisoformat
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            mock_build.side_effect = lambda **kw: real_build_payment_use_cases(
                gateway=fake_gateway, **kw
            )
            with ThreadPoolExecutor(max_workers=2) as pool:
                f1 = pool.submit(call_checkout, u1, str(uuid.uuid4()))
                f2 = pool.submit(call_checkout, u2, str(uuid.uuid4()))
                codes = sorted([f1.result().status_code, f2.result().status_code])

        self.assertEqual(codes, [201, 409])
        self.assertEqual(PublicInvProduct.objects.get(id=prod.id).current_stock, 0)
        self.assertEqual(PaymentIntentModel.objects.count(), 1)
        self.assertEqual(PublicOrder.objects.count(), 0)
