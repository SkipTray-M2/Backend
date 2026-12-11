"""Focused tests for Task 13B (6B-10 / RUN-04): 300s hold expiry, polling promotion, and Uni Admin ledger."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
import unittest
from unittest.mock import patch
import uuid

from django.db import connection
from django.test import override_settings
from django.urls import include, path
from rest_framework import status
from rest_framework.test import APITestCase

from application.payments.ports import GatewaySessionResult, GatewayStatusResult
from application.payments.use_cases import (
    CreatePaymentIntentCommand,
    CreatePaymentIntentUseCase,
    GetPaymentIntentStatusUseCase,
    PaymentIntentItemInput,
)
from infrastructure.payments.repositories import DjangoPaymentIntentRepository
from infrastructure.persistence.models import (
    PublicCanteen,
    PublicCanteenTaxConfig,
    PublicInvProduct,
    PublicLunchSlotConfig,
    PublicMenuItem,
    PublicProfile,
    PublicTenant,
)
from infrastructure.persistence.payment_models import PaymentIntentModel
from infrastructure.persistence.uow import DjangoUnitOfWork
from interface.v1.payments.views import build_payment_use_cases as real_build_payment_use_cases
from interface.v1.tests import TEST_JWT_SECRET, _build_ddl_statements, _make_supabase_jwt
from tests.test_paid_canteen_guard_and_ledger_api import EXPECTED_RECORD_KEYS
from tests.test_payment_intents_api import _build_payment_intents_ddl

urlpatterns = [
    path("api/v1/payments/", include("interface.v1.payments.urls")),
]


class _FakeGateway:
    def __init__(self) -> None:
        self.status_by_order: dict[str, GatewayStatusResult] = {}
        self.status_calls: list[str] = []

    def create_session(
        self,
        *,
        provider_order_id: str,
        amount_paise: int,
        currency: str,
        customer_id: str,
        customer_phone: str,
    ) -> GatewaySessionResult:
        return GatewaySessionResult(
            provider_order_id=provider_order_id,
            payment_session_id=f"sess_{provider_order_id}",
            upi_uri=f"upi://pay?tr={provider_order_id}",
            payment_url=f"https://pay.example.test/{provider_order_id}",
        )

    def fetch_status(self, *, provider_order_id: str) -> GatewayStatusResult:
        self.status_calls.append(provider_order_id)
        return self.status_by_order.get(
            provider_order_id,
            GatewayStatusResult(
                provider_order_id=provider_order_id,
                raw_status="PENDING",
                is_paid=False,
                paid_amount_paise=None,
                currency="INR",
            ),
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


@override_settings(
    ROOT_URLCONF=__name__,
    SUPABASE_JWT_SECRET=TEST_JWT_SECRET,
    SUPABASE_URL="",
    SECURE_SSL_REDIRECT=False,
)
class Task13BHoldExpiryPollingAndLedgerTests(APITestCase):
    """Task 13B verification for 300s hold TTL, polling order promotion, and Uni Admin ledger."""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        is_pg = connection.vendor == "postgresql"
        with connection.cursor() as cursor:
            for ddl in _build_ddl_statements(is_pg):
                cursor.execute(ddl)
            canteen_cols = {
                col.name
                for col in connection.introspection.get_table_description(cursor, "canteens")
            }
            if "is_paid_canteen" not in canteen_cols:
                cursor.execute(
                    "ALTER TABLE canteens ADD COLUMN is_paid_canteen BOOLEAN NOT NULL DEFAULT FALSE"
                )
            for ddl in _build_payment_intents_ddl(is_pg):
                cursor.execute(ddl)

    @classmethod
    def tearDownClass(cls) -> None:
        with connection.cursor() as cursor:
            for table in (
                "payment_webhook_events",
                "payment_intents",
                "orders",
                "canteen_tax_configs",
                "lunch_slot_configs",
                "menu_items",
                "inv_products",
                "canteens",
                "profiles",
                "tenants",
            ):
                cursor.execute(f"DROP TABLE IF EXISTS {table}")
        super().tearDownClass()

    def setUp(self) -> None:
        self.fixed_utc = datetime(2026, 12, 10, 5, 0, 0, tzinfo=UTC)
        self.repo = DjangoPaymentIntentRepository()
        self.gateway = _FakeGateway()

        self.tenant = PublicTenant.objects.create(
            id=uuid.uuid4(),
            name="Task13B University",
            slug="task13b-uni",
            is_active=True,
        )
        self.other_tenant = PublicTenant.objects.create(
            id=uuid.uuid4(),
            name="Other University",
            slug="other-13b-uni",
            is_active=True,
        )
        self.canteen = PublicCanteen.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            name="Central Kitchen",
            is_active=True,
        )
        self.second_canteen = PublicCanteen.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            name="North Kiosk",
            is_active=True,
        )
        PublicCanteenTaxConfig.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            gst_rate_percent=Decimal("5.00"),
            is_tax_inclusive=True,
        )
        PublicLunchSlotConfig.objects.create(
            id=uuid.uuid4(),
            canteen_id=self.canteen.id,
            tenant_id=self.tenant.id,
            default_slot_capacity=10,
            max_concurrent_orders=10,
            slot_capacities={"12:00": 5},
        )
        self.product = PublicInvProduct.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            product_name="Idli Plate",
            current_stock=3,
        )
        self.menu_item = PublicMenuItem.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            name="Idli Plate",
            price=Decimal("40.00"),
            inv_product_id=self.product.id,
            is_sold_out=False,
        )

        self.student_1 = PublicProfile.objects.create(
            id=uuid.uuid4(),
            name="Student One",
            role="STUDENT",
            tenant_id=self.tenant.id,
        )
        self.student_2 = PublicProfile.objects.create(
            id=uuid.uuid4(),
            name="Student Two",
            role="STUDENT",
            tenant_id=self.tenant.id,
        )
        self.uni_admin = PublicProfile.objects.create(
            id=uuid.uuid4(),
            name="Uni Admin",
            role="UNI_ADMIN",
            tenant_id=self.tenant.id,
        )
        self.canteen_admin = PublicProfile.objects.create(
            id=uuid.uuid4(),
            name="Canteen Admin",
            role="CANTEEN_ADMIN",
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
        )

    def _create_hold(self, *, user_id: uuid.UUID, qty: int) -> dict:
        uc = CreatePaymentIntentUseCase(
            DjangoUnitOfWork,
            self.repo,
            {"ZOHO_PAY": self.gateway},
        )
        return uc.execute(
            CreatePaymentIntentCommand(
                tenant_id=self.tenant.id,
                user_id=user_id,
                canteen_id=self.canteen.id,
                pickup_slot="12:00",
                idempotency_key=str(uuid.uuid4()),
                provider="ZOHO_PAY",
                customer_phone="9999999999",
                items=[PaymentIntentItemInput(menu_item_id=self.menu_item.id, quantity=qty)],
                now_utc=self.fixed_utc,
            )
        )

    # ------------------------------------------------------------------
    # Requirement A: 300-second stock hold expiry and release
    # ------------------------------------------------------------------
    def test_hold_valid_before_300s_and_expires_at_300s_boundary_idempotently(self) -> None:
        created = self._create_hold(user_id=self.student_1.id, qty=2)
        intent_id = uuid.UUID(created["intent_id"])
        self.assertEqual(PublicInvProduct.objects.get(id=self.product.id).current_stock, 1)

        status_uc = GetPaymentIntentStatusUseCase(
            DjangoUnitOfWork,
            self.repo,
            {"ZOHO_PAY": self.gateway},
        )

        # At 299 seconds (before 300s expiry), hold remains valid & stock stays reserved
        at_299s = self.fixed_utc + timedelta(seconds=299)
        before_res = status_uc.execute(
            tenant_id=self.tenant.id,
            actor_user_id=self.student_1.id,
            intent_id=intent_id,
            now_utc=at_299s,
        )
        self.assertEqual(before_res["status"], "PENDING")
        self.assertEqual(PublicInvProduct.objects.get(id=self.product.id).current_stock, 1)

        # At exact 300-second boundary, hold expires and reserved stock is released
        at_300s = self.fixed_utc + timedelta(seconds=300)
        expired_res = status_uc.execute(
            tenant_id=self.tenant.id,
            actor_user_id=self.student_1.id,
            intent_id=intent_id,
            now_utc=at_300s,
        )
        self.assertEqual(expired_res["status"], "EXPIRED")
        self.assertIsNone(expired_res["order_id"])
        self.assertEqual(PublicInvProduct.objects.get(id=self.product.id).current_stock, 3)

        # Repeated expiry processing (both use case and repository) does not double-release stock
        repeat_res = status_uc.execute(
            tenant_id=self.tenant.id,
            actor_user_id=self.student_1.id,
            intent_id=intent_id,
            now_utc=at_300s + timedelta(seconds=10),
        )
        self.assertEqual(repeat_res["status"], "EXPIRED")
        self.repo.expire_intent_and_release_stock(
            intent_id=intent_id,
            now_utc=at_300s + timedelta(seconds=20),
        )
        self.assertEqual(PublicInvProduct.objects.get(id=self.product.id).current_stock, 3)

    def test_multiple_expired_holds_release_stock_while_active_hold_remains_reserved(self) -> None:
        hold_1 = self._create_hold(user_id=self.student_1.id, qty=1)
        hold_2 = self._create_hold(user_id=self.student_2.id, qty=2)
        self.assertEqual(PublicInvProduct.objects.get(id=self.product.id).current_stock, 0)
        self.assertTrue(PublicMenuItem.objects.get(id=self.menu_item.id).is_sold_out)

        # Extend hold_2 expiry by 60 seconds so hold_1 expires before hold_2
        PaymentIntentModel.objects.filter(id=hold_2["intent_id"]).update(
            expires_at=self.fixed_utc + timedelta(seconds=360)
        )

        status_uc = GetPaymentIntentStatusUseCase(
            DjangoUnitOfWork,
            self.repo,
            {"ZOHO_PAY": self.gateway},
        )
        at_300s = self.fixed_utc + timedelta(seconds=300)

        # hold_1 expires -> releases 1 unit; hold_2 stays PENDING -> keeps 2 units reserved
        r1 = status_uc.execute(
            tenant_id=self.tenant.id,
            actor_user_id=self.student_1.id,
            intent_id=uuid.UUID(hold_1["intent_id"]),
            now_utc=at_300s,
        )
        r2 = status_uc.execute(
            tenant_id=self.tenant.id,
            actor_user_id=self.student_2.id,
            intent_id=uuid.UUID(hold_2["intent_id"]),
            now_utc=at_300s,
        )
        self.assertEqual(r1["status"], "EXPIRED")
        self.assertEqual(r2["status"], "PENDING")
        self.assertEqual(PublicInvProduct.objects.get(id=self.product.id).current_stock, 1)
        self.assertFalse(PublicMenuItem.objects.get(id=self.menu_item.id).is_sold_out)

        # At 360s, hold_2 also expires -> all 3 units restored
        r2_exp = status_uc.execute(
            tenant_id=self.tenant.id,
            actor_user_id=self.student_2.id,
            intent_id=uuid.UUID(hold_2["intent_id"]),
            now_utc=self.fixed_utc + timedelta(seconds=360),
        )
        self.assertEqual(r2_exp["status"], "EXPIRED")
        self.assertEqual(PublicInvProduct.objects.get(id=self.product.id).current_stock, 3)

    # ------------------------------------------------------------------
    # Requirement B: Polling-based order promotion
    # ------------------------------------------------------------------
    def test_polling_promotes_paid_intent_once_and_reclaims_released_stock(self) -> None:
        # Student 1 reserves all 3 units, then hold expires at 300s
        hold_1 = self._create_hold(user_id=self.student_1.id, qty=3)
        self.assertEqual(PublicInvProduct.objects.get(id=self.product.id).current_stock, 0)

        promotions: list[uuid.UUID] = []

        def _promote(intent: dict, gw_status: GatewayStatusResult) -> uuid.UUID:
            order_id = uuid.uuid4()
            promotions.append(order_id)
            return order_id

        status_uc = GetPaymentIntentStatusUseCase(
            DjangoUnitOfWork,
            self.repo,
            {"ZOHO_PAY": self.gateway},
            settlement_handler=_promote,
        )

        # Hold 1 expires at 300s -> stock released
        status_uc.execute(
            tenant_id=self.tenant.id,
            actor_user_id=self.student_1.id,
            intent_id=uuid.UUID(hold_1["intent_id"]),
            now_utc=self.fixed_utc + timedelta(seconds=300),
        )
        self.assertEqual(PublicInvProduct.objects.get(id=self.product.id).current_stock, 3)

        # Student 2 can now reserve freed stock and get promoted via polling
        hold_2 = CreatePaymentIntentUseCase(
            DjangoUnitOfWork,
            self.repo,
            {"ZOHO_PAY": self.gateway},
        ).execute(
            CreatePaymentIntentCommand(
                tenant_id=self.tenant.id,
                user_id=self.student_2.id,
                canteen_id=self.canteen.id,
                pickup_slot="12:00",
                idempotency_key=str(uuid.uuid4()),
                provider="ZOHO_PAY",
                customer_phone="8888888888",
                items=[PaymentIntentItemInput(menu_item_id=self.menu_item.id, quantity=2)],
                now_utc=self.fixed_utc + timedelta(seconds=305),
            )
        )
        intent_2 = PaymentIntentModel.objects.get(id=hold_2["intent_id"])

        # While gateway still PENDING, intent remains waiting (no promotion)
        waiting_res = status_uc.execute(
            tenant_id=self.tenant.id,
            actor_user_id=self.student_2.id,
            intent_id=intent_2.id,
            now_utc=self.fixed_utc + timedelta(seconds=320),
        )
        self.assertEqual(waiting_res["status"], "PENDING")
        self.assertIsNone(waiting_res["order_id"])
        self.assertEqual(len(promotions), 0)

        # Gateway reports PAID -> polling promotes once
        self.gateway.status_by_order[intent_2.provider_order_id] = GatewayStatusResult(
            provider_order_id=intent_2.provider_order_id,
            raw_status="PAID",
            is_paid=True,
            paid_amount_paise=intent_2.amount_paise,
            currency="INR",
            transaction_reference_number="UTR_POLL_13B",
        )
        promoted_res = status_uc.execute(
            tenant_id=self.tenant.id,
            actor_user_id=self.student_2.id,
            intent_id=intent_2.id,
            now_utc=self.fixed_utc + timedelta(seconds=330),
        )
        self.assertEqual(promoted_res["status"], "PAID")
        self.assertIsNotNone(promoted_res["order_id"])
        self.assertEqual(len(promotions), 1)

        # Repeated polling returns same order_id and never promotes twice
        repeat_promoted = status_uc.execute(
            tenant_id=self.tenant.id,
            actor_user_id=self.student_2.id,
            intent_id=intent_2.id,
            now_utc=self.fixed_utc + timedelta(seconds=340),
        )
        self.assertEqual(repeat_promoted, promoted_res)
        self.assertEqual(len(promotions), 1)

    def test_polling_reconciliation_acquires_for_update_lock_and_avoids_double_settlement(self) -> None:
        hold = self._create_hold(user_id=self.student_1.id, qty=1)
        intent = PaymentIntentModel.objects.get(id=hold["intent_id"])
        self.gateway.status_by_order[intent.provider_order_id] = GatewayStatusResult(
            provider_order_id=intent.provider_order_id,
            raw_status="PAID",
            is_paid=True,
            paid_amount_paise=intent.amount_paise,
            currency="INR",
            transaction_reference_number="UTR_LOCK_13B",
        )

        promotions: list[uuid.UUID] = []

        def _promote(locked_intent: dict, gw_status: GatewayStatusResult) -> uuid.UUID:
            oid = uuid.uuid4()
            promotions.append(oid)
            return oid

        status_uc = GetPaymentIntentStatusUseCase(
            DjangoUnitOfWork,
            self.repo,
            {"ZOHO_PAY": self.gateway},
            settlement_handler=_promote,
        )

        with patch.object(self.repo, "get_by_id", wraps=self.repo.get_by_id) as spy_get:
            res = status_uc.execute(
                tenant_id=self.tenant.id,
                actor_user_id=self.student_1.id,
                intent_id=intent.id,
                now_utc=self.fixed_utc + timedelta(seconds=60),
            )
        self.assertEqual(res["status"], "PAID")
        self.assertEqual(len(promotions), 1)
        self.assertTrue(
            any(call.kwargs.get("for_update") is True for call in spy_get.call_args_list),
            "Expected GetPaymentIntentStatusUseCase to lock intent with for_update=True",
        )

    def test_real_api_polling_endpoint_300s_expiry_and_paid_reconciliation(self) -> None:
        student_headers = {
            "HTTP_AUTHORIZATION": f"Bearer {_make_supabase_jwt(self.student_1.id)}",
        }
        with (
            patch("application.payments.use_cases.datetime") as mock_dt,
            patch("interface.v1.payments.views.build_payment_use_cases") as mock_build,
        ):
            mock_dt.now.return_value = self.fixed_utc
            mock_dt.fromisoformat = datetime.fromisoformat
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            mock_build.side_effect = lambda **kw: real_build_payment_use_cases(
                gateway=self.gateway, **kw
            )

            # 1. Create intent via real HTTP endpoint -> reserves 2 units (3 -> 1)
            create_resp = self.client.post(
                "/api/v1/payments/intents",
                {
                    "canteen_id": str(self.canteen.id),
                    "pickup_slot": "12:00",
                    "provider": "ZOHO_PAY",
                    "items": [{"menu_item_id": str(self.menu_item.id), "quantity": 2}],
                },
                format="json",
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                **student_headers,
            )
            self.assertEqual(create_resp.status_code, status.HTTP_201_CREATED)
            intent_id = create_resp.data["intent_id"]
            self.assertEqual(PublicInvProduct.objects.get(id=self.product.id).current_stock, 1)

            # 2. Poll real HTTP status endpoint at 299s -> still PENDING
            mock_dt.now.return_value = self.fixed_utc + timedelta(seconds=299)
            resp_299 = self.client.get(
                f"/api/v1/payments/intents/{intent_id}/status",
                **student_headers,
            )
            self.assertEqual(resp_299.status_code, status.HTTP_200_OK)
            self.assertEqual(resp_299.data, {"status": "PENDING", "order_id": None})
            self.assertEqual(PublicInvProduct.objects.get(id=self.product.id).current_stock, 1)

            # 3. Poll real HTTP status endpoint at 300s -> EXPIRED + stock released (1 -> 3)
            mock_dt.now.return_value = self.fixed_utc + timedelta(seconds=300)
            resp_300 = self.client.get(
                f"/api/v1/payments/intents/{intent_id}/status",
                **student_headers,
            )
            self.assertEqual(resp_300.status_code, status.HTTP_200_OK)
            self.assertEqual(resp_300.data, {"status": "EXPIRED", "order_id": None})
            self.assertEqual(PublicInvProduct.objects.get(id=self.product.id).current_stock, 3)

            # 4. New intent via real HTTP endpoint reconciles PAID via real API polling
            mock_dt.now.return_value = self.fixed_utc + timedelta(seconds=305)
            create_2 = self.client.post(
                "/api/v1/payments/intents",
                {
                    "canteen_id": str(self.canteen.id),
                    "pickup_slot": "12:00",
                    "provider": "ZOHO_PAY",
                    "items": [{"menu_item_id": str(self.menu_item.id), "quantity": 1}],
                },
                format="json",
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                **student_headers,
            )
            self.assertEqual(create_2.status_code, status.HTTP_201_CREATED)
            intent_2 = PaymentIntentModel.objects.get(id=create_2.data["intent_id"])
            self.gateway.status_by_order[intent_2.provider_order_id] = GatewayStatusResult(
                provider_order_id=intent_2.provider_order_id,
                raw_status="PAID",
                is_paid=True,
                paid_amount_paise=intent_2.amount_paise,
                currency="INR",
                transaction_reference_number="UTR_REAL_API_13B",
            )
            poll_paid = self.client.get(
                f"/api/v1/payments/intents/{intent_2.id}/status",
                **student_headers,
            )
            self.assertEqual(poll_paid.status_code, status.HTTP_200_OK)
            # Current build_payment_use_cases() wires settlement_handler=None
            self.assertEqual(poll_paid.data, {"status": "PAID", "order_id": None})

    # ------------------------------------------------------------------
    # Requirement C: Uni Admin payments ledger enrichment & isolation
    # ------------------------------------------------------------------
    def test_uni_admin_ledger_enrichment_pagination_filtering_and_isolation(self) -> None:
        paid_order_id = uuid.uuid4()
        missing_canteen_id = uuid.uuid4()

        paid_intent = PaymentIntentModel.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            user_id=self.student_1.id,
            idempotency_key=str(uuid.uuid4()),
            request_hash="h1",
            cart_snapshot=[],
            pickup_slot=self.fixed_utc + timedelta(minutes=30),
            amount_paise=8000,
            currency="INR",
            provider="ZOHO_PAY",
            provider_order_id="zp_ledger_paid_1",
            status="PAID",
            order_id=paid_order_id,
            expires_at=self.fixed_utc + timedelta(minutes=5),
            created_at=self.fixed_utc + timedelta(seconds=30),
        )
        pending_intent = PaymentIntentModel.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.second_canteen.id,
            user_id=self.student_2.id,
            idempotency_key=str(uuid.uuid4()),
            request_hash="h2",
            cart_snapshot=[],
            pickup_slot=self.fixed_utc + timedelta(minutes=30),
            amount_paise=4000,
            currency="INR",
            provider="ZOHO_PAY",
            provider_order_id="zp_ledger_pending_2",
            status="PENDING",
            order_id=uuid.uuid4(),  # non-PAID must expose order_id=None
            expires_at=self.fixed_utc + timedelta(minutes=5),
            created_at=self.fixed_utc + timedelta(seconds=20),
        )
        orphan_canteen_intent = PaymentIntentModel.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=missing_canteen_id,
            user_id=self.student_1.id,
            idempotency_key=str(uuid.uuid4()),
            request_hash="h3",
            cart_snapshot=[],
            pickup_slot=self.fixed_utc + timedelta(minutes=30),
            amount_paise=5000,
            currency="INR",
            provider="ZOHO_PAY",
            provider_order_id="zp_ledger_orphan_3",
            status="EXPIRED",
            order_id=None,
            expires_at=self.fixed_utc + timedelta(minutes=5),
            created_at=self.fixed_utc + timedelta(seconds=10),
        )
        # Other tenant intent must be isolated
        PaymentIntentModel.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.other_tenant.id,
            canteen_id=uuid.uuid4(),
            user_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            request_hash="h4",
            cart_snapshot=[],
            pickup_slot=self.fixed_utc + timedelta(minutes=30),
            amount_paise=9000,
            currency="INR",
            provider="ZOHO_PAY",
            provider_order_id="zp_ledger_other_tenant",
            status="PAID",
            order_id=uuid.uuid4(),
            expires_at=self.fixed_utc + timedelta(minutes=5),
            created_at=self.fixed_utc + timedelta(seconds=40),
        )

        # Unauthenticated -> 401
        unauth = self.client.get("/api/v1/payments/intents")
        self.assertEqual(unauth.status_code, status.HTTP_401_UNAUTHORIZED)

        # Student -> 403
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {_make_supabase_jwt(self.student_1.id)}")
        forbidden = self.client.get("/api/v1/payments/intents")
        self.assertEqual(forbidden.status_code, status.HTTP_403_FORBIDDEN)

        # Uni Admin pagination & enrichment
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {_make_supabase_jwt(self.uni_admin.id)}")
        page1 = self.client.get("/api/v1/payments/intents?page=1&page_size=2")
        self.assertEqual(page1.status_code, status.HTTP_200_OK)
        body1 = page1.json()
        self.assertEqual(body1["count"], 3)
        self.assertEqual(body1["page"], 1)
        self.assertEqual(body1["page_size"], 2)
        self.assertEqual(len(body1["results"]), 2)
        for row in body1["results"]:
            self.assertEqual(set(row.keys()), EXPECTED_RECORD_KEYS)

        self.assertEqual(body1["results"][0]["id"], str(paid_intent.id))
        self.assertEqual(body1["results"][0]["canteen_name"], "Central Kitchen")
        self.assertEqual(body1["results"][0]["order_id"], str(paid_order_id))

        self.assertEqual(body1["results"][1]["id"], str(pending_intent.id))
        self.assertEqual(body1["results"][1]["canteen_name"], "North Kiosk")
        self.assertIsNone(body1["results"][1]["order_id"])

        # Page 2 returns orphan-canteen intent safely with canteen_name=""
        page2 = self.client.get("/api/v1/payments/intents?page=2&page_size=2")
        self.assertEqual(page2.status_code, status.HTTP_200_OK)
        body2 = page2.json()
        self.assertEqual(len(body2["results"]), 1)
        self.assertEqual(body2["results"][0]["id"], str(orphan_canteen_intent.id))
        self.assertEqual(body2["results"][0]["canteen_name"], "")

        # Canteen filter works for UNI_ADMIN
        filtered = self.client.get(f"/api/v1/payments/intents?canteen_id={self.canteen.id}")
        self.assertEqual(filtered.status_code, status.HTTP_200_OK)
        self.assertEqual(filtered.json()["count"], 1)
        self.assertEqual(filtered.json()["results"][0]["id"], str(paid_intent.id))

        # Canteen Admin is scoped to assigned canteen
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {_make_supabase_jwt(self.canteen_admin.id)}"
        )
        canteen_resp = self.client.get("/api/v1/payments/intents")
        self.assertEqual(canteen_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(canteen_resp.json()["count"], 1)
        self.assertEqual(canteen_resp.json()["results"][0]["id"], str(paid_intent.id))
