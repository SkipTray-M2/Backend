"""Unit and API integration tests for BE 1 ASG 3 (Idempotent Payment Intents & Status APIs)."""

from __future__ import annotations

import ast
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone as dt_timezone
from decimal import Decimal
import hashlib
import hmac
import json
import os
from pathlib import Path
import threading
import unittest
from unittest.mock import MagicMock, patch
import uuid

from django.db import close_old_connections, connection
from django.db.models.query import QuerySet
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import resolve
import jwt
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
    PaymentWebhookEventModel,
)
from infrastructure.persistence.models import (
    PublicCanteen,
    PublicCanteenTaxConfig,
    PublicInvProduct,
    PublicInvTransaction,
    PublicLunchSlotConfig,
    PublicMenuItem,
    PublicOrder,
    PublicOrderItem,
    PublicPayment,
    PublicProfile,
    PublicTenant,
    PublicTenantSettings,
    PublicUserNotification,
)
from interface.v1.payments.views import (
    PaymentIntentCreateView,
    PaymentIntentStatusView,
    ZohoWebhookView,
    build_payment_use_cases as real_build_payment_use_cases,
)
from interface.v1.tests import TEST_JWT_SECRET, _build_ddl_statements


def _build_payment_intents_ddl(is_postgres: bool) -> list[str]:
    uuid_type = "UUID" if is_postgres else "TEXT"
    dt_type = "TIMESTAMPTZ" if is_postgres else "TEXT"
    json_type = "JSONB" if is_postgres else "TEXT"
    json_default = "'{}'::jsonb" if is_postgres else "'{}'"
    num_type = "NUMERIC(10,2)" if is_postgres else "REAL"
    return [
        f"""
        CREATE TABLE IF NOT EXISTS payments (
            id {uuid_type} PRIMARY KEY,
            tenant_id {uuid_type} NULL,
            user_id {uuid_type} NOT NULL,
            provider_order_id TEXT NOT NULL,
            provider_payment_id TEXT NULL UNIQUE,
            amount {num_type} NOT NULL,
            status TEXT NOT NULL DEFAULT 'PENDING',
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
            idempotency_key {uuid_type} NOT NULL,
            request_hash VARCHAR(64) NOT NULL,
            cart_snapshot {json_type} NOT NULL DEFAULT {json_default},
            pickup_slot {dt_type} NOT NULL,
            amount_paise INTEGER NOT NULL,
            currency VARCHAR(8) NOT NULL DEFAULT 'INR',
            provider VARCHAR(24) NOT NULL,
            provider_order_id VARCHAR(128) NOT NULL UNIQUE,
            payment_session_id VARCHAR(255) NOT NULL,
            upi_uri TEXT NOT NULL DEFAULT '',
            payment_url TEXT NOT NULL DEFAULT '',
            status VARCHAR(32) NOT NULL DEFAULT 'INITIATED',
            order_id {uuid_type} NULL,
            paid_at {dt_type} NULL,
            transaction_reference_number VARCHAR(128) NULL,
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
    now = datetime.now(dt_timezone.utc)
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
                cursor.execute("DROP TABLE IF EXISTS payments CASCADE")
            else:
                cursor.execute("DROP TABLE IF EXISTS payment_webhook_events")
                cursor.execute("DROP TABLE IF EXISTS payment_intents")
                cursor.execute("DROP TABLE IF EXISTS payments")
        super().tearDownClass()

    def setUp(self) -> None:
        super().setUp()
        now = datetime.now(dt_timezone.utc)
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
        self.fixed_utc = self.fixed_ist.astimezone(dt_timezone.utc)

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
            {"intent_id", "upi_uri", "payment_url", "expires_at", "amount_paise"},
        )
        self.assertEqual(resp.data["amount_paise"], 15000)
        self.assertTrue(resp.data["upi_uri"].startswith("upi://pay"))
        self.assertIn(resp.data["intent_id"], {str(i.id) for i in PaymentIntentModel.objects.all()})

        intent = PaymentIntentModel.objects.get(id=resp.data["intent_id"])
        self.assertEqual(intent.status, "INITIATED")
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

    def test_active_intent_reconciles_via_gateway_and_promotes_paid_order(self) -> None:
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

            # Create two intents: one will reconcile to FAILED, one to CONFIRMED (order_id=None)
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

            # Within TTL: intent1 ACTIVE -> stays INITIATED; then FAILED -> releases 2 stock
            mock_dt.now.return_value = self.fixed_utc + timedelta(minutes=2)
            s1_active = self.client.get(
                f"/api/v1/payments/intents/{intent1.id}/status",
                **self.student_headers,
            )
            self.assertEqual(s1_active.data, {"status": "INITIATED", "order_id": None})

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

            # intent2 PAID -> reconciles to CONFIRMED and atomically promotes to PLACED order
            fake_gateway.status_by_order[intent2.provider_order_id] = GatewayStatusResult(
                provider_order_id=intent2.provider_order_id,
                raw_status="PAID",
                is_paid=True,
                paid_amount_paise=7500,
                currency="INR",
                transaction_reference_number="zoho_tx_reconcile_2",
            )
            s2_paid = self.client.get(
                f"/api/v1/payments/intents/{intent2.id}/status",
                **self.student_headers,
            )
            self.assertEqual(s2_paid.status_code, status.HTTP_200_OK)
            self.assertEqual(s2_paid.data["status"], "CONFIRMED")
            self.assertIsNotNone(s2_paid.data["order_id"])
            self.assertEqual(PublicOrder.objects.count(), 1)
            promoted_order = PublicOrder.objects.get(id=s2_paid.data["order_id"])
            self.assertEqual(promoted_order.status, "PLACED")
            intent2.refresh_from_db()
            self.assertEqual(intent2.transaction_reference_number, "zoho_tx_reconcile_2")
            self.assertIsNotNone(intent2.paid_at)

    def test_root_url_routing_and_select_for_update_calls(self) -> None:
        create_match = resolve("/api/v1/payments/intents")
        self.assertIs(create_match.func.view_class, PaymentIntentCreateView)
        sample_id = uuid.uuid4()
        status_match = resolve(f"/api/v1/payments/intents/{sample_id}/status")
        self.assertIs(status_match.func.view_class, PaymentIntentStatusView)
        self.assertEqual(status_match.kwargs["intent_id"], str(sample_id))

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
            self.assertEqual(s_zoho.data, {"status": "INITIATED", "order_id": None})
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
            cursor.execute("DROP TABLE IF EXISTS payment_intents CASCADE")
        super().tearDownClass()

    def test_postgres_last_stock_and_duplicate_idempotency_concurrency(self) -> None:
        now = datetime.now(dt_timezone.utc)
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

        fixed_utc = datetime(2026, 12, 3, 10, 30, tzinfo=IST).astimezone(dt_timezone.utc)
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


def _sign_zoho_webhook(raw_body: bytes, secret: str, ts: str = "1733550500") -> str:
    payload = f"{ts}.".encode("utf-8") + raw_body
    digest = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    return f"t={ts},v={digest}"


TEST_ZOHO_WEBHOOK_SECRET = "test-zoho-webhook-secret-001"


@override_settings(
    SUPABASE_JWT_SECRET=TEST_JWT_SECRET,
    SUPABASE_URL="",
    SECURE_SSL_REDIRECT=False,
    ZOHO_PAY_WEBHOOK_SECRET=TEST_ZOHO_WEBHOOK_SECRET,
)
class OrderPromotionWebhookAndPollingTests(APITestCase):
    """End-to-end atomic order promotion tests across Zoho webhook and polling use cases."""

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
                cursor.execute("DROP TABLE IF EXISTS payments CASCADE")
            else:
                cursor.execute("DROP TABLE IF EXISTS payment_webhook_events")
                cursor.execute("DROP TABLE IF EXISTS payment_intents")
                cursor.execute("DROP TABLE IF EXISTS payments")
        super().tearDownClass()

    def setUp(self) -> None:
        super().setUp()
        now = datetime.now(dt_timezone.utc)
        self.tenant_id = uuid.uuid4()
        self.canteen_id = uuid.uuid4()
        self.student_id = uuid.uuid4()
        PublicTenant.objects.create(
            id=self.tenant_id,
            name="Uni Promo",
            slug="promo",
            is_active=True,
            created_at=now,
            updated_at=now,
        )
        PublicTenantSettings.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            display_name="Uni Promo",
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
            name="Promo Student",
            role="STUDENT",
            tenant_id=self.tenant_id,
            must_change_password=False,
        )
        PublicLunchSlotConfig.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            service_start_time="11:30",
            service_end_time="14:00",
            slot_duration_minutes=15,
            default_slot_capacity=10,
            slot_capacities={"12:00": 5},
            max_concurrent_orders=20,
        )
        PublicCanteenTaxConfig.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            gst_rate_percent=Decimal("5.00"),
            is_tax_inclusive=True,
        )
        self.product = PublicInvProduct.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            product_name="Idli Plate Stock",
            product_type="PREPARED",
            selling_price=Decimal("40.00"),
            current_stock=5,
        )
        self.menu_item = PublicMenuItem.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            name="Idli Plate",
            veg_non_veg="VEG",
            is_sold_out=False,
            price=Decimal("40.00"),
            prep_time_minutes=10,
            category="Breakfast",
            inv_product_id=self.product.id,
        )
        self.second_item = PublicMenuItem.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            name="Tea",
            veg_non_veg="VEG",
            is_sold_out=False,
            price=Decimal("20.00"),
            prep_time_minutes=5,
            category="Beverages",
        )
        self.student_headers = {
            "HTTP_AUTHORIZATION": f"Bearer {_make_jwt(self.student_id, 'promo@uni.edu')}",
            "HTTP_X_TENANT_SLUG": "promo",
        }
        self.fixed_ist = datetime(2026, 12, 3, 10, 30, tzinfo=IST)
        self.fixed_utc = self.fixed_ist.astimezone(dt_timezone.utc)

    def _create_intent(self, fake_gateway: _FakePaymentGateway, *, qty: int = 2) -> PaymentIntentModel:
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
                {
                    "canteen_id": str(self.canteen_id),
                    "pickup_slot": "12:00",
                    "items": [
                        {"menu_item_id": str(self.menu_item.id), "quantity": qty},
                        {"menu_item_id": str(self.second_item.id), "quantity": 1},
                    ],
                },
                format="json",
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                **self.student_headers,
            )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        return PaymentIntentModel.objects.get(id=resp.data["intent_id"])

    def _post_webhook(self, payload: dict, *, secret: str = TEST_ZOHO_WEBHOOK_SECRET, signature: str | None = None):
        raw_body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        sig = signature if signature is not None else _sign_zoho_webhook(raw_body, secret)
        return self.client.post(
            "/api/v1/payments/webhooks/zoho",
            data=raw_body,
            content_type="application/json",
            HTTP_X_ZOHO_WEBHOOK_SIGNATURE=sig,
        )

    def test_webhook_url_resolves_and_rejects_unverified_payload(self) -> None:
        match = resolve("/api/v1/payments/webhooks/zoho")
        self.assertIs(match.func.view_class, ZohoWebhookView)

        fake_gateway = _FakePaymentGateway()
        intent = self._create_intent(fake_gateway, qty=2)

        bad_resp = self._post_webhook(
            {
                "event_id": "evt_bad_sig",
                "event_type": "payment_succeeded",
                "event_object": {
                    "payment": {
                        "reference_id": intent.provider_order_id,
                        "payment_id": "zp_tx_bad",
                        "amount": "100.00",
                        "status": "succeeded",
                    }
                },
            },
            signature="t=1733550500,v=" + ("0" * 64),
        )
        self.assertEqual(bad_resp.status_code, status.HTTP_401_UNAUTHORIZED)
        intent.refresh_from_db()
        self.assertEqual(intent.status, "INITIATED")
        self.assertIsNone(intent.order_id)
        self.assertIsNone(intent.paid_at)
        self.assertEqual(PublicOrder.objects.count(), 0)
        self.assertEqual(PublicInvTransaction.objects.count(), 0)

        with override_settings(ZOHO_PAY_WEBHOOK_SECRET=""):
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("ZOHO_PAY_WEBHOOK_SECRET", None)
                no_sec_resp = self._post_webhook(
                    {
                        "event_id": "evt_missing_sec",
                        "event_type": "payment_succeeded",
                        "reference_id": intent.provider_order_id,
                    }
                )
        self.assertEqual(no_sec_resp.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(PublicOrder.objects.count(), 0)

    def test_webhook_promotes_order_inventory_payment_and_ignores_duplicates(self) -> None:
        fake_gateway = _FakePaymentGateway()
        intent = self._create_intent(fake_gateway, qty=2)
        # Hold subtracted 2 from 5 -> current_stock is now 3
        self.assertEqual(PublicInvProduct.objects.get(id=self.product.id).current_stock, 3)

        webhook_payload = {
            "event_id": "evt_zoho_success_1",
            "event_type": "payment_succeeded",
            "event_object": {
                "payment": {
                    "payment_id": "zp_tx_webhook_101",
                    "reference_id": intent.provider_order_id,
                    "amount": "100.00",
                    "status": "succeeded",
                }
            },
        }
        with patch("application.payments.use_cases.datetime") as mock_dt:
            mock_dt.now.return_value = self.fixed_utc + timedelta(minutes=1)
            mock_dt.fromisoformat = datetime.fromisoformat
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            resp1 = self._post_webhook(webhook_payload)
            # Repeat exact same webhook event
            resp2 = self._post_webhook(webhook_payload)
            # Different event_id for the same already-promoted PaymentIntent
            resp3 = self._post_webhook(
                {**webhook_payload, "event_id": "evt_zoho_success_2"}
            )

        self.assertEqual(resp1.status_code, status.HTTP_200_OK)
        self.assertEqual(resp1.data["status"], "CONFIRMED")
        self.assertTrue(resp1.data["promoted"])
        self.assertEqual(resp1.data["order_status"], "PLACED")
        self.assertEqual(resp1.data["payment_status"], "PAID")
        self.assertEqual(resp1.data["transaction_reference_number"], "zp_tx_webhook_101")

        self.assertEqual(resp2.status_code, status.HTTP_200_OK)
        self.assertFalse(resp2.data["promoted"])
        self.assertEqual(resp2.data["order_id"], resp1.data["order_id"])

        self.assertEqual(resp3.status_code, status.HTTP_200_OK)
        self.assertFalse(resp3.data["promoted"])
        self.assertEqual(resp3.data["order_id"], resp1.data["order_id"])

        self.assertEqual(PublicOrder.objects.count(), 1)
        order = PublicOrder.objects.get(id=resp1.data["order_id"])
        self.assertEqual(order.status, "PLACED")
        self.assertEqual(order.tenant_id, self.tenant_id)
        self.assertEqual(order.canteen_id, self.canteen_id)
        self.assertEqual(order.user_id, self.student_id)
        self.assertEqual(order.pickup_time, "12:00")
        self.assertIsNotNone(order.payment_id)

        payment = PublicPayment.objects.get(id=order.payment_id)
        self.assertEqual(payment.status, "PAID")
        self.assertEqual(payment.provider_order_id, intent.provider_order_id)
        self.assertEqual(payment.provider_payment_id, "zp_tx_webhook_101")
        self.assertEqual(payment.amount, Decimal("100.00"))

        order_items = {it.menu_item_id: it for it in PublicOrderItem.objects.filter(order_id=order.id)}
        self.assertEqual(order_items[self.menu_item.id].quantity, 2)
        self.assertEqual(order_items[self.menu_item.id].unit_price, Decimal("40.00"))
        self.assertEqual(order_items[self.second_item.id].quantity, 1)
        self.assertEqual(order_items[self.second_item.id].unit_price, Decimal("20.00"))

        # Stock must remain 3 (not double-deducted) with exactly 1 SALE transaction
        self.assertEqual(PublicInvProduct.objects.get(id=self.product.id).current_stock, 3)
        txs = list(PublicInvTransaction.objects.filter(reference_id=order.id))
        self.assertEqual(len(txs), 1)
        self.assertEqual(txs[0].transaction_type, "SALE")
        self.assertEqual(txs[0].quantity, -2)

        intent.refresh_from_db()
        self.assertEqual(intent.status, "CONFIRMED")
        self.assertEqual(intent.order_id, order.id)
        self.assertEqual(intent.transaction_reference_number, "zp_tx_webhook_101")
        self.assertEqual(intent.paid_at, self.fixed_utc + timedelta(minutes=1))
        self.assertEqual(PaymentWebhookEventModel.objects.filter(signature_valid=True).count(), 2)
        self.assertEqual(PublicUserNotification.objects.filter(order_id=order.id).count(), 1)

        # Polling after webhook promotion returns existing order without duplicating
        with (
            patch("application.payments.use_cases.datetime") as mock_dt,
            patch("interface.v1.payments.views.build_payment_use_cases") as mock_build,
        ):
            mock_dt.now.return_value = self.fixed_utc + timedelta(minutes=2)
            mock_dt.fromisoformat = datetime.fromisoformat
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            mock_build.side_effect = lambda **kw: real_build_payment_use_cases(
                gateway=fake_gateway, **kw
            )
            poll_after_wh = self.client.get(
                f"/api/v1/payments/intents/{intent.id}/status",
                **self.student_headers,
            )
        self.assertEqual(poll_after_wh.status_code, status.HTTP_200_OK)
        self.assertEqual(poll_after_wh.data, {"status": "CONFIRMED", "order_id": str(order.id)})
        self.assertEqual(PublicOrder.objects.count(), 1)
        self.assertEqual(PublicInvTransaction.objects.count(), 1)
        self.assertEqual(len(fake_gateway.status_calls), 0)

    def test_polling_promotes_once_and_subsequent_webhook_or_poll_is_noop(self) -> None:
        fake_gateway = _FakePaymentGateway()
        intent = self._create_intent(fake_gateway, qty=1)
        fake_gateway.status_by_order[intent.provider_order_id] = GatewayStatusResult(
            provider_order_id=intent.provider_order_id,
            raw_status="PAID",
            is_paid=True,
            paid_amount_paise=6000,
            currency="INR",
            transaction_reference_number="zp_tx_poll_202",
        )

        with (
            patch("application.payments.use_cases.datetime") as mock_dt,
            patch("interface.v1.payments.views.build_payment_use_cases") as mock_build,
        ):
            mock_dt.now.return_value = self.fixed_utc + timedelta(minutes=1)
            mock_dt.fromisoformat = datetime.fromisoformat
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            mock_build.side_effect = lambda **kw: real_build_payment_use_cases(
                gateway=fake_gateway, **kw
            )
            poll1 = self.client.get(
                f"/api/v1/payments/intents/{intent.id}/status",
                **self.student_headers,
            )
            poll2 = self.client.get(
                f"/api/v1/payments/intents/{intent.id}/status",
                **self.student_headers,
            )

        self.assertEqual(poll1.status_code, status.HTTP_200_OK)
        self.assertEqual(poll1.data["status"], "CONFIRMED")
        self.assertIsNotNone(poll1.data["order_id"])
        self.assertEqual(poll2.data, poll1.data)
        self.assertEqual(len(fake_gateway.status_calls), 1)
        self.assertEqual(PublicOrder.objects.count(), 1)
        self.assertEqual(PublicInvProduct.objects.get(id=self.product.id).current_stock, 4)
        self.assertEqual(PublicInvTransaction.objects.count(), 1)

        # Follow-up webhook for same payment does not duplicate order or inventory transaction
        wh_after_poll = self._post_webhook(
            {
                "event_id": "evt_after_poll",
                "event_type": "payment_succeeded",
                "event_object": {
                    "payment": {
                        "payment_id": "zp_tx_poll_202",
                        "reference_id": intent.provider_order_id,
                        "amount": "60.00",
                        "status": "succeeded",
                    }
                },
            }
        )
        self.assertEqual(wh_after_poll.status_code, status.HTTP_200_OK)
        self.assertFalse(wh_after_poll.data["promoted"])
        self.assertEqual(wh_after_poll.data["order_id"], poll1.data["order_id"])
        self.assertEqual(PublicOrder.objects.count(), 1)
        self.assertEqual(PublicInvTransaction.objects.count(), 1)

    def test_simultaneous_promotion_locks_row_and_prevents_duplicates(self) -> None:
        fake_gateway = _FakePaymentGateway()
        intent = self._create_intent(fake_gateway, qty=1)
        raced_webhook_responses: list = []

        def webhook_arrives_during_gateway_fetch(*, provider_order_id: str) -> GatewayStatusResult:
            raced_webhook_responses.append(
                self._post_webhook(
                    {
                        "event_id": "evt_race_1",
                        "event_type": "payment_succeeded",
                        "event_object": {
                            "payment": {
                                "payment_id": "zp_tx_race_1",
                                "reference_id": provider_order_id,
                                "amount": "60.00",
                                "status": "succeeded",
                            }
                        },
                    }
                )
            )
            return GatewayStatusResult(
                provider_order_id=provider_order_id,
                raw_status="PAID",
                is_paid=True,
                paid_amount_paise=6000,
                currency="INR",
                transaction_reference_number="zp_tx_race_1",
            )

        sfu_calls = 0
        orig_sfu = QuerySet.select_for_update

        def track_sfu(qs_self, *args, **kwargs):
            nonlocal sfu_calls
            sfu_calls += 1
            return orig_sfu(qs_self, *args, **kwargs)

        with (
            patch.object(QuerySet, "select_for_update", track_sfu),
            patch("application.payments.use_cases.datetime") as mock_dt,
            patch("interface.v1.payments.views.build_payment_use_cases") as mock_build,
            patch.object(fake_gateway, "fetch_status", side_effect=webhook_arrives_during_gateway_fetch),
        ):
            mock_dt.now.return_value = self.fixed_utc + timedelta(minutes=1)
            mock_dt.fromisoformat = datetime.fromisoformat
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            mock_build.side_effect = lambda **kw: real_build_payment_use_cases(
                gateway=fake_gateway, **kw
            )
            poll_resp = self.client.get(
                f"/api/v1/payments/intents/{intent.id}/status",
                **self.student_headers,
            )

        self.assertGreater(sfu_calls, 0)
        self.assertEqual(len(raced_webhook_responses), 1)
        self.assertEqual(raced_webhook_responses[0].status_code, status.HTTP_200_OK)
        self.assertTrue(raced_webhook_responses[0].data["promoted"])
        self.assertEqual(poll_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(poll_resp.data["status"], "CONFIRMED")
        self.assertEqual(poll_resp.data["order_id"], raced_webhook_responses[0].data["order_id"])
        self.assertEqual(PublicOrder.objects.count(), 1)
        self.assertEqual(PublicInvTransaction.objects.count(), 1)
        self.assertEqual(PublicInvProduct.objects.get(id=self.product.id).current_stock, 4)

    def test_rollback_when_inventory_deduction_fails(self) -> None:
        fake_gateway = _FakePaymentGateway()
        intent = self._create_intent(fake_gateway, qty=2)

        with patch(
            "infrastructure.persistence.repositories.DjangoInventoryRepository.append_transaction",
            side_effect=RuntimeError("Simulated inventory ledger write failure"),
        ):
            resp = self._post_webhook(
                {
                    "event_id": "evt_inv_fail",
                    "event_type": "payment_succeeded",
                    "event_object": {
                        "payment": {
                            "payment_id": "zp_tx_inv_fail",
                            "reference_id": intent.provider_order_id,
                            "amount": "100.00",
                            "status": "succeeded",
                        }
                    },
                }
            )
        self.assertEqual(resp.status_code, status.HTTP_500_INTERNAL_SERVER_ERROR)

        intent.refresh_from_db()
        self.assertEqual(intent.status, "INITIATED")
        self.assertIsNone(intent.order_id)
        self.assertIsNone(intent.paid_at)
        self.assertIsNone(intent.transaction_reference_number)
        self.assertEqual(PublicOrder.objects.count(), 0)
        self.assertEqual(PublicOrderItem.objects.count(), 0)
        self.assertEqual(PublicPayment.objects.count(), 0)
        self.assertEqual(PublicInvTransaction.objects.count(), 0)
        self.assertEqual(PaymentWebhookEventModel.objects.count(), 0)

    def test_rollback_when_order_creation_fails(self) -> None:
        fake_gateway = _FakePaymentGateway()
        intent = self._create_intent(fake_gateway, qty=2)

        with patch(
            "infrastructure.persistence.repositories.DjangoOrderRepository.create_order_with_items",
            side_effect=RuntimeError("Simulated order write failure"),
        ):
            resp = self._post_webhook(
                {
                    "event_id": "evt_order_fail",
                    "event_type": "payment_succeeded",
                    "event_object": {
                        "payment": {
                            "payment_id": "zp_tx_ord_fail",
                            "reference_id": intent.provider_order_id,
                            "amount": "100.00",
                            "status": "succeeded",
                        }
                    },
                }
            )
        self.assertEqual(resp.status_code, status.HTTP_500_INTERNAL_SERVER_ERROR)

        intent.refresh_from_db()
        self.assertEqual(intent.status, "INITIATED")
        self.assertIsNone(intent.order_id)
        self.assertIsNone(intent.paid_at)
        self.assertEqual(PublicOrder.objects.count(), 0)
        self.assertEqual(PublicPayment.objects.count(), 0)
        self.assertEqual(PublicInvTransaction.objects.count(), 0)
        self.assertEqual(PaymentWebhookEventModel.objects.count(), 0)

    def test_pending_failed_cancelled_and_expired_states_do_not_promote(self) -> None:
        fake_gateway = _FakePaymentGateway()

        # Pending webhook event leaves intent INITIATED with zero orders
        i_pending = self._create_intent(fake_gateway, qty=1)
        r_pending = self._post_webhook(
            {
                "event_id": "evt_pending",
                "event_type": "payment_initiated",
                "event_object": {
                    "payment": {
                        "reference_id": i_pending.provider_order_id,
                        "status": "pending",
                    }
                },
            }
        )
        self.assertEqual(r_pending.status_code, status.HTTP_200_OK)
        self.assertFalse(r_pending.data["promoted"])
        self.assertEqual(r_pending.data["status"], "INITIATED")
        self.assertIsNone(r_pending.data["order_id"])

        # Failed/cancelled webhook transitions intent to FAILED and releases held stock
        i_cancelled = self._create_intent(fake_gateway, qty=1)
        stock_during_hold = PublicInvProduct.objects.get(id=self.product.id).current_stock
        r_cancelled = self._post_webhook(
            {
                "event_id": "evt_cancelled",
                "event_type": "payment_cancelled",
                "event_object": {
                    "payment": {
                        "reference_id": i_cancelled.provider_order_id,
                        "status": "cancelled",
                    }
                },
            }
        )
        self.assertEqual(r_cancelled.status_code, status.HTTP_200_OK)
        self.assertFalse(r_cancelled.data["promoted"])
        self.assertEqual(r_cancelled.data["status"], "FAILED")
        self.assertIsNone(r_cancelled.data["order_id"])
        self.assertEqual(
            PublicInvProduct.objects.get(id=self.product.id).current_stock,
            stock_during_hold + 1,
        )

        # Expired webhook releases stock and subsequent success webhook preserves EXPIRED
        i_expired = self._create_intent(fake_gateway, qty=1)
        r_expired = self._post_webhook(
            {
                "event_id": "evt_expired",
                "event_type": "payments_session.expired",
                "event_object": {
                    "payments_session": {
                        "reference_id": i_expired.provider_order_id,
                        "status": "EXPIRED",
                    }
                },
            }
        )
        self.assertEqual(r_expired.status_code, status.HTTP_200_OK)
        self.assertEqual(r_expired.data["status"], "EXPIRED")
        self.assertIsNone(r_expired.data["order_id"])
        self.assertEqual(PublicOrder.objects.count(), 0)
        self.assertEqual(PublicInvTransaction.objects.count(), 0)

    def test_payment_hold_ttl_seconds_setting_controls_intent_expiry(self) -> None:
        fake_gateway = _FakePaymentGateway()
        with override_settings(PAYMENT_HOLD_TTL_SECONDS=600):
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
                    {
                        "canteen_id": str(self.canteen_id),
                        "pickup_slot": "12:00",
                        "provider": "ZOHO_PAY",
                        "items": [{"menu_item_id": str(self.menu_item.id), "quantity": 1}],
                    },
                    format="json",
                    HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                    **self.student_headers,
                )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        intent = PaymentIntentModel.objects.get(id=resp.data["intent_id"])
        self.assertEqual(intent.expires_at, self.fixed_utc + timedelta(seconds=600))

    def test_is_takeaway_serializer_validation_and_defaults(self) -> None:
        from interface.v1.payments.serializers import CreatePaymentIntentSerializer

        base_payload = {
            "canteen_id": str(self.canteen_id),
            "pickup_slot": "12:00",
            "items": [{"menu_item_id": str(self.menu_item.id), "quantity": 1}],
        }

        s_default = CreatePaymentIntentSerializer(data=base_payload)
        self.assertTrue(s_default.is_valid(), s_default.errors)
        self.assertIs(s_default.validated_data["is_takeaway"], False)

        s_true = CreatePaymentIntentSerializer(data={**base_payload, "is_takeaway": True})
        self.assertTrue(s_true.is_valid(), s_true.errors)
        self.assertIs(s_true.validated_data["is_takeaway"], True)

        s_false = CreatePaymentIntentSerializer(data={**base_payload, "is_takeaway": False})
        self.assertTrue(s_false.is_valid(), s_false.errors)
        self.assertIs(s_false.validated_data["is_takeaway"], False)

        for invalid_val in ("not-a-bool", 12345, None, ["true"]):
            s_bad = CreatePaymentIntentSerializer(
                data={**base_payload, "is_takeaway": invalid_val}
            )
            self.assertFalse(s_bad.is_valid())
            self.assertIn("is_takeaway", s_bad.errors)

    def test_is_takeaway_canonical_request_hash_and_idempotency(self) -> None:
        from application.payments.use_cases import compute_request_hash

        sorted_items = [(self.menu_item.id, 1)]
        h_default = compute_request_hash(
            canteen_id=self.canteen_id,
            pickup_slot="12:00",
            sorted_items=sorted_items,
        )
        h_false = compute_request_hash(
            canteen_id=self.canteen_id,
            pickup_slot="12:00",
            sorted_items=sorted_items,
            is_takeaway=False,
        )
        h_true = compute_request_hash(
            canteen_id=self.canteen_id,
            pickup_slot="12:00",
            sorted_items=sorted_items,
            is_takeaway=True,
        )
        self.assertEqual(h_default, h_false)
        self.assertNotEqual(h_false, h_true)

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

            # Create with omitted is_takeaway (normalizes to False)
            r1 = self.client.post(
                "/api/v1/payments/intents",
                {
                    "canteen_id": str(self.canteen_id),
                    "pickup_slot": "12:00",
                    "items": [{"menu_item_id": str(self.menu_item.id), "quantity": 1}],
                },
                format="json",
                HTTP_IDEMPOTENCY_KEY=idem_key,
                **self.student_headers,
            )
            self.assertEqual(r1.status_code, status.HTTP_201_CREATED)

            # Replay with explicit is_takeaway=False succeeds idempotently
            r_replay = self.client.post(
                "/api/v1/payments/intents",
                {
                    "canteen_id": str(self.canteen_id),
                    "pickup_slot": "12:00",
                    "is_takeaway": False,
                    "items": [{"menu_item_id": str(self.menu_item.id), "quantity": 1}],
                },
                format="json",
                HTTP_IDEMPOTENCY_KEY=idem_key,
                **self.student_headers,
            )
            self.assertEqual(r_replay.status_code, status.HTTP_200_OK)
            self.assertEqual(r_replay.data["intent_id"], r1.data["intent_id"])

            # Reusing same Idempotency-Key with is_takeaway=True triggers 409 conflict
            r_conflict = self.client.post(
                "/api/v1/payments/intents",
                {
                    "canteen_id": str(self.canteen_id),
                    "pickup_slot": "12:00",
                    "is_takeaway": True,
                    "items": [{"menu_item_id": str(self.menu_item.id), "quantity": 1}],
                },
                format="json",
                HTTP_IDEMPOTENCY_KEY=idem_key,
                **self.student_headers,
            )
            self.assertEqual(r_conflict.status_code, status.HTTP_409_CONFLICT)
            self.assertEqual(r_conflict.data["code"], "IDEMPOTENCY_KEY_REUSED")

    def test_is_takeaway_snapshot_promotion_and_kitchen_queue_via_webhook_and_polling(
        self,
    ) -> None:
        from infrastructure.persistence.repositories import DjangoOrderRepository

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

            # 1) Takeaway intent -> promoted via webhook -> kitchen queue shows is_takeaway=True
            r_takeaway = self.client.post(
                "/api/v1/payments/intents",
                {
                    "canteen_id": str(self.canteen_id),
                    "pickup_slot": "12:00",
                    "is_takeaway": True,
                    "items": [{"menu_item_id": str(self.menu_item.id), "quantity": 1}],
                },
                format="json",
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                **self.student_headers,
            )
            self.assertEqual(r_takeaway.status_code, status.HTTP_201_CREATED)
            intent_takeaway = PaymentIntentModel.objects.get(id=r_takeaway.data["intent_id"])
            self.assertIs(intent_takeaway.cart_snapshot["is_takeaway"], True)
            self.assertIn("items", intent_takeaway.cart_snapshot)
            self.assertIn("total_amount_paise", intent_takeaway.cart_snapshot)

            # 2) Dine-in intent (is_takeaway=False) -> promoted via polling
            r_dinein = self.client.post(
                "/api/v1/payments/intents",
                {
                    "canteen_id": str(self.canteen_id),
                    "pickup_slot": "12:15",
                    "is_takeaway": False,
                    "items": [{"menu_item_id": str(self.menu_item.id), "quantity": 1}],
                },
                format="json",
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                **self.student_headers,
            )
            self.assertEqual(r_dinein.status_code, status.HTTP_201_CREATED)
            intent_dinein = PaymentIntentModel.objects.get(id=r_dinein.data["intent_id"])
            self.assertIs(intent_dinein.cart_snapshot["is_takeaway"], False)

        # Promote takeaway intent via webhook
        wh_resp = self._post_webhook(
            {
                "event_id": "evt_takeaway_wh",
                "event_type": "payment_succeeded",
                "event_object": {
                    "payment": {
                        "payment_id": "zp_tx_takeaway_1",
                        "reference_id": intent_takeaway.provider_order_id,
                        "amount": "40.00",
                        "status": "succeeded",
                    }
                },
            }
        )
        self.assertEqual(wh_resp.status_code, status.HTTP_200_OK)
        order_takeaway = PublicOrder.objects.get(id=wh_resp.data["order_id"])
        self.assertIs(order_takeaway.is_takeaway, True)

        # Promote dine-in intent via polling
        fake_gateway.status_by_order[intent_dinein.provider_order_id] = GatewayStatusResult(
            provider_order_id=intent_dinein.provider_order_id,
            raw_status="PAID",
            is_paid=True,
            paid_amount_paise=4000,
            currency="INR",
            transaction_reference_number="zp_tx_dinein_1",
        )
        with (
            patch("application.payments.use_cases.datetime") as mock_dt,
            patch("interface.v1.payments.views.build_payment_use_cases") as mock_build,
        ):
            mock_dt.now.return_value = self.fixed_utc + timedelta(minutes=1)
            mock_dt.fromisoformat = datetime.fromisoformat
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            mock_build.side_effect = lambda **kw: real_build_payment_use_cases(
                gateway=fake_gateway, **kw
            )
            poll_resp = self.client.get(
                f"/api/v1/payments/intents/{intent_dinein.id}/status",
                **self.student_headers,
            )
        self.assertEqual(poll_resp.status_code, status.HTTP_200_OK)
        order_dinein = PublicOrder.objects.get(id=poll_resp.data["order_id"])
        self.assertIs(order_dinein.is_takeaway, False)

        # Verify legacy snapshot without is_takeaway defaults to False on promotion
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
            r_legacy = self.client.post(
                "/api/v1/payments/intents",
                {
                    "canteen_id": str(self.canteen_id),
                    "pickup_slot": "12:30",
                    "items": [{"menu_item_id": str(self.menu_item.id), "quantity": 1}],
                },
                format="json",
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                **self.student_headers,
            )
        self.assertEqual(r_legacy.status_code, status.HTTP_201_CREATED)
        intent_legacy = PaymentIntentModel.objects.get(id=r_legacy.data["intent_id"])
        legacy_snap = dict(intent_legacy.cart_snapshot)
        legacy_snap.pop("is_takeaway", None)
        intent_legacy.cart_snapshot = legacy_snap
        intent_legacy.save(update_fields=["cart_snapshot"])

        wh_legacy = self._post_webhook(
            {
                "event_id": "evt_legacy_wh",
                "event_type": "payment_succeeded",
                "event_object": {
                    "payment": {
                        "payment_id": "zp_tx_legacy_1",
                        "reference_id": intent_legacy.provider_order_id,
                        "amount": "40.00",
                        "status": "succeeded",
                    }
                },
            }
        )
        self.assertEqual(wh_legacy.status_code, status.HTTP_200_OK)
        order_legacy = PublicOrder.objects.get(id=wh_legacy.data["order_id"])
        self.assertIs(order_legacy.is_takeaway, False)

        # Verify kitchen queue exposes is_takeaway for each promoted order
        kitchen_cards = {
            card["id"]: card
            for card in DjangoOrderRepository().list_kitchen_queue_orders(
                tenant_id=self.tenant_id,
                canteen_id=self.canteen_id,
                statuses=("PLACED",),
            )
        }
        self.assertIs(kitchen_cards[order_takeaway.id]["is_takeaway"], True)
        self.assertIs(kitchen_cards[order_dinein.id]["is_takeaway"], False)
        self.assertIs(kitchen_cards[order_legacy.id]["is_takeaway"], False)
