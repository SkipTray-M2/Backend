"""Tests for Dine-In (is_takeaway=False) vs. Takeaway (is_takeaway=True) order & payment flows."""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.db import connection
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from application.payments.ports import GatewaySessionResult, GatewayStatusResult
from application.payments.use_cases import PromotePaymentIntentToOrderUseCase
from domain.canteens.scheduling import IST
from domain.payments.entities import PaymentStatus
from infrastructure.persistence.models import (
    PublicCanteen,
    PublicCanteenTaxConfig,
    PublicInvProduct,
    PublicLunchSlotConfig,
    PublicMenuItem,
    PublicOrder,
    PublicProfile,
    PublicTenant,
)
from infrastructure.persistence.payment_models import PaymentIntentModel
from infrastructure.persistence.repositories import DjangoOrderRepository
from interface.v1.tests import (
    TEST_JWT_SECRET,
    _build_ddl_statements,
    _make_supabase_jwt,
)
from tests.test_payment_intents_api import _build_payment_intents_ddl


class _FakeSessionGateway:
    def __init__(self, *, paid_amount_paise: int = 4000) -> None:
        self._paid_amount_paise = paid_amount_paise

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
        return GatewayStatusResult(
            provider_order_id=provider_order_id,
            raw_status="PAID",
            is_paid=True,
            paid_amount_paise=self._paid_amount_paise,
            currency="INR",
            transaction_reference_number=f"tx_{provider_order_id}",
        )


@override_settings(
    SUPABASE_JWT_SECRET=TEST_JWT_SECRET,
    SUPABASE_URL="",
    SECURE_SSL_REDIRECT=False,
)
class DineInVsTakeawayTests(APITestCase):
    """Verify is_takeaway persistence and summary responses for Dine-In vs. Takeaway."""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        is_pg = connection.vendor == "postgresql"
        with connection.cursor() as cursor:
            for ddl in _build_ddl_statements(is_pg):
                cursor.execute(ddl)
            for ddl in _build_payment_intents_ddl(is_pg):
                cursor.execute(ddl)

    def setUp(self) -> None:
        with connection.cursor() as cursor:
            for table in (
                "payment_webhook_events",
                "payment_intents",
                "order_items",
                "orders",
                "menu_items",
                "inv_products",
                "lunch_slot_configs",
                "canteens",
                "profiles",
                "tenants",
            ):
                cursor.execute(f"DELETE FROM {table}")

        self.tenant = PublicTenant.objects.create(
            id=uuid.uuid4(),
            name="Toggle Univ",
            slug="toggle-univ",
            is_active=True,
        )
        self.canteen = PublicCanteen.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            name="North Canteen",
            code="NC",
            is_active=True,
        )
        PublicLunchSlotConfig.objects.create(
            id=uuid.uuid4(),
            canteen_id=self.canteen.id,
            is_lunch_enabled=True,
            is_sunday_closed=False,
            slot_mode="CUSTOM",
            custom_slots=["12:00", "12:30"],
            disabled_slots=[],
            slot_capacities={"12:00": 20, "12:30": 20},
            default_slot_capacity=20,
            max_concurrent_orders=30,
            min_notice_minutes=5,
            order_cutoff_minutes=5,
            kitchen_parallelism=3,
            max_items_per_order=5,
        )
        PublicCanteenTaxConfig.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            gst_rate_percent=Decimal("5.00"),
            is_tax_inclusive=True,
        )
        self.student_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=self.student_id,
            name="Student Toggle",
            role="STUDENT",
            tenant_id=self.tenant.id,
            must_change_password=False,
        )
        self.student_token = _make_supabase_jwt(self.student_id, "student@toggle.edu")
        self.product = PublicInvProduct.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            product_name="Idli Batter",
            current_stock=20,
            min_stock=1,
        )
        self.menu_item = PublicMenuItem.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            name="Idli Plate",
            veg_non_veg="VEG",
            is_sold_out=False,
            price=Decimal("40.00"),
            prep_time_minutes=10,
            category="Breakfast",
            inv_product_id=self.product.id,
        )

    def test_place_order_persists_and_returns_dine_in_and_takeaway_flags(self) -> None:
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {self.student_token}",
            HTTP_X_TENANT_SLUG=self.tenant.slug,
        )
        fixed_ist = datetime(2026, 12, 3, 11, 0, tzinfo=IST)

        with (
            patch("application.canteens.consumer_use_cases.datetime") as mock_c_dt,
            patch("application.orders.consumer_use_cases.datetime") as mock_o_dt,
        ):
            mock_c_dt.now.return_value = fixed_ist
            mock_c_dt.combine = datetime.combine
            mock_o_dt.now.return_value = fixed_ist
            mock_o_dt.combine = datetime.combine

            r_dine_in = self.client.post(
                "/api/v1/orders/",
                {
                    "canteen_id": str(self.canteen.id),
                    "pickup_time": "12:00",
                    "is_takeaway": False,
                    "idempotency_key": str(uuid.uuid4()),
                    "items": [{"menu_item_id": str(self.menu_item.id), "quantity": 1}],
                },
                format="json",
            )
            r_takeaway = self.client.post(
                "/api/v1/orders/",
                {
                    "canteen_id": str(self.canteen.id),
                    "pickup_time": "12:30",
                    "is_takeaway": True,
                    "idempotency_key": str(uuid.uuid4()),
                    "items": [{"menu_item_id": str(self.menu_item.id), "quantity": 1}],
                },
                format="json",
            )

        self.assertEqual(r_dine_in.status_code, status.HTTP_201_CREATED)
        self.assertFalse(r_dine_in.json()["is_takeaway"])
        self.assertFalse(PublicOrder.objects.get(id=r_dine_in.json()["id"]).is_takeaway)

        self.assertEqual(r_takeaway.status_code, status.HTTP_201_CREATED)
        self.assertTrue(r_takeaway.json()["is_takeaway"])
        self.assertTrue(PublicOrder.objects.get(id=r_takeaway.json()["id"]).is_takeaway)

        r_active = self.client.get("/api/v1/orders/active")
        self.assertEqual(r_active.status_code, status.HTTP_200_OK)
        by_id = {row["id"]: row for row in r_active.json()["results"]}
        self.assertFalse(by_id[r_dine_in.json()["id"]]["is_takeaway"])
        self.assertTrue(by_id[r_takeaway.json()["id"]]["is_takeaway"])

    def test_payment_intent_stores_and_promotes_is_takeaway_for_dine_in_and_takeaway(self) -> None:
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {self.student_token}",
            HTTP_X_TENANT_SLUG=self.tenant.slug,
        )
        fixed_utc = datetime(2026, 12, 3, 5, 30, tzinfo=UTC)
        from interface.v1.payments.views import build_payment_use_cases as real_build_payment

        promoter = PromotePaymentIntentToOrderUseCase(DjangoOrderRepository())

        with (
            patch("application.payments.use_cases.datetime") as mock_dt,
            patch("application.orders.consumer_use_cases.datetime") as mock_order_dt,
            patch(
                "interface.v1.payments.views.build_payment_use_cases",
                side_effect=lambda **kw: real_build_payment(gateway=_FakeSessionGateway(), **kw),
            ),
        ):
            for dt_mock in (mock_dt, mock_order_dt):
                dt_mock.now.return_value = fixed_utc
                dt_mock.fromisoformat = datetime.fromisoformat
                dt_mock.side_effect = lambda *a, **kw: datetime(*a, **kw)

            for expected_takeaway, slot_label in ((False, "12:00"), (True, "12:30")):
                resp = self.client.post(
                    "/api/v1/payments/intents",
                    {
                        "canteen_id": str(self.canteen.id),
                        "pickup_slot": slot_label,
                        "is_takeaway": expected_takeaway,
                        "items": [{"menu_item_id": str(self.menu_item.id), "quantity": 1}],
                    },
                    format="json",
                    HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                )
                self.assertEqual(resp.status_code, status.HTTP_201_CREATED, resp.content)
                intent_id = uuid.UUID(resp.json()["intent_id"])
                intent_obj = PaymentIntentModel.objects.get(id=intent_id)
                self.assertEqual(
                    bool(intent_obj.cart_snapshot.get("is_takeaway")),
                    expected_takeaway,
                )

                # Promote intent to order and verify persisted is_takeaway
                intent_obj.status = PaymentStatus.PAID.value
                intent_obj.save(update_fields=["status"])
                order_id = promoter.execute(
                    {
                        "id": intent_obj.id,
                        "tenant_id": intent_obj.tenant_id,
                        "canteen_id": intent_obj.canteen_id,
                        "user_id": intent_obj.user_id,
                        "amount_paise": intent_obj.amount_paise,
                        "subtotal_paise": intent_obj.subtotal_paise,
                        "gst_amount_paise": intent_obj.gst_amount_paise,
                        "currency": intent_obj.currency,
                        "cart_snapshot": intent_obj.cart_snapshot,
                        "pickup_slot": intent_obj.pickup_slot,
                    },
                    {
                        "amount_paise": intent_obj.amount_paise,
                        "paid_amount_paise": intent_obj.amount_paise,
                        "currency": intent_obj.currency,
                    },
                )
                self.assertEqual(
                    PublicOrder.objects.get(id=order_id).is_takeaway,
                    expected_takeaway,
                )
                # Expire/clean active hold before next iteration
                PaymentIntentModel.objects.filter(id=intent_id).update(status=PaymentStatus.EXPIRED.value)

    def test_zoho_webhook_promotes_takeaway_intent_with_is_takeaway_true(self) -> None:
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {self.student_token}",
            HTTP_X_TENANT_SLUG=self.tenant.slug,
        )
        fixed_utc = datetime(2026, 12, 3, 5, 30, tzinfo=UTC)
        fixed_ms = 1_733_550_999_000
        webhook_secret = "wh_takeaway_test_secret"
        from interface.v1.payments.views import build_payment_use_cases as real_build_payment

        with (
            patch("application.payments.use_cases.datetime") as mock_dt,
            patch("application.orders.consumer_use_cases.datetime") as mock_order_dt,
            patch(
                "interface.v1.payments.views.build_payment_use_cases",
                side_effect=lambda **kw: real_build_payment(gateway=_FakeSessionGateway(), **kw),
            ),
        ):
            for dt_mock in (mock_dt, mock_order_dt):
                dt_mock.now.return_value = fixed_utc
                dt_mock.fromisoformat = datetime.fromisoformat
                dt_mock.side_effect = lambda *a, **kw: datetime(*a, **kw)

            r_create = self.client.post(
                "/api/v1/payments/intents",
                {
                    "canteen_id": str(self.canteen.id),
                    "pickup_slot": "12:00",
                    "is_takeaway": True,
                    "items": [{"menu_item_id": str(self.menu_item.id), "quantity": 1}],
                },
                format="json",
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
            )
        self.assertEqual(r_create.status_code, status.HTTP_201_CREATED)
        intent_obj = PaymentIntentModel.objects.get(id=r_create.json()["intent_id"])

        body = json.dumps(
            {
                "event_id": "evt_takeaway_webhook_1",
                "event_type": "payment_succeeded",
                "event_object": {
                    "payments_session": {
                        "reference_id": intent_obj.provider_order_id,
                        "status": "PAID",
                        "amount_paise": intent_obj.amount_paise,
                        "currency": intent_obj.currency,
                    }
                },
            }
        ).encode("utf-8")
        sig = hmac.new(
            webhook_secret.encode("utf-8"),
            f"{fixed_ms}.".encode("utf-8") + body,
            hashlib.sha256,
        ).hexdigest()

        self.client.credentials()
        with (
            override_settings(PAYMENT_WEBHOOK_SECRET=webhook_secret),
            patch("domain.payments.webhook_security.time.time_ns", return_value=fixed_ms * 1_000_000),
            patch("application.payments.use_cases.datetime") as mock_dt,
        ):
            mock_dt.now.return_value = fixed_utc
            mock_dt.fromisoformat = datetime.fromisoformat
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)

            r_wh = self.client.post(
                "/api/v1/payments/webhooks/zoho/",
                data=body,
                content_type="application/json",
                HTTP_X_ZOHO_WEBHOOK_SIGNATURE=f"t={fixed_ms},v={sig}",
            )

        self.assertEqual(r_wh.status_code, status.HTTP_200_OK)
        self.assertEqual(r_wh.json()["status"], PaymentStatus.PAID.value)
        order_id = r_wh.json()["order_id"]
        self.assertIsNotNone(order_id)
        self.assertTrue(PublicOrder.objects.get(id=order_id).is_takeaway)

    def test_status_polling_promotes_takeaway_intent_and_idempotency_rejects_toggle_mismatch(self) -> None:
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {self.student_token}",
            HTTP_X_TENANT_SLUG=self.tenant.slug,
        )
        fixed_utc = datetime(2026, 12, 3, 5, 30, tzinfo=UTC)
        from interface.v1.payments.views import build_payment_use_cases as real_build_payment

        idem_key = str(uuid.uuid4())
        with (
            patch("application.payments.use_cases.datetime") as mock_dt,
            patch("application.orders.consumer_use_cases.datetime") as mock_order_dt,
            patch(
                "interface.v1.payments.views.build_payment_use_cases",
                side_effect=lambda **kw: real_build_payment(gateway=_FakeSessionGateway(), **kw),
            ),
        ):
            for dt_mock in (mock_dt, mock_order_dt):
                dt_mock.now.return_value = fixed_utc
                dt_mock.fromisoformat = datetime.fromisoformat
                dt_mock.side_effect = lambda *a, **kw: datetime(*a, **kw)

            # 1) Create Dine-In intent
            r_dine = self.client.post(
                "/api/v1/payments/intents",
                {
                    "canteen_id": str(self.canteen.id),
                    "pickup_slot": "12:00",
                    "is_takeaway": False,
                    "items": [{"menu_item_id": str(self.menu_item.id), "quantity": 1}],
                },
                format="json",
                HTTP_IDEMPOTENCY_KEY=idem_key,
            )
            self.assertEqual(r_dine.status_code, status.HTTP_201_CREATED)

            # 2) Same Idempotency-Key with same is_takeaway=False replays 200
            r_replay = self.client.post(
                "/api/v1/payments/intents",
                {
                    "canteen_id": str(self.canteen.id),
                    "pickup_slot": "12:00",
                    "is_takeaway": False,
                    "items": [{"menu_item_id": str(self.menu_item.id), "quantity": 1}],
                },
                format="json",
                HTTP_IDEMPOTENCY_KEY=idem_key,
            )
            self.assertEqual(r_replay.status_code, status.HTTP_200_OK)

            # 3) Same Idempotency-Key with conflicting is_takeaway=True rejects 409
            r_conflict = self.client.post(
                "/api/v1/payments/intents",
                {
                    "canteen_id": str(self.canteen.id),
                    "pickup_slot": "12:00",
                    "is_takeaway": True,
                    "items": [{"menu_item_id": str(self.menu_item.id), "quantity": 1}],
                },
                format="json",
                HTTP_IDEMPOTENCY_KEY=idem_key,
            )
            self.assertEqual(r_conflict.status_code, status.HTTP_409_CONFLICT)

            # Expire Dine-In hold, create a Takeaway intent, and poll status to promote
            PaymentIntentModel.objects.filter(id=r_dine.json()["intent_id"]).update(
                status=PaymentStatus.EXPIRED.value
            )
            r_take = self.client.post(
                "/api/v1/payments/intents",
                {
                    "canteen_id": str(self.canteen.id),
                    "pickup_slot": "12:30",
                    "is_takeaway": True,
                    "items": [{"menu_item_id": str(self.menu_item.id), "quantity": 1}],
                },
                format="json",
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
            )
            self.assertEqual(r_take.status_code, status.HTTP_201_CREATED)
            take_id = r_take.json()["intent_id"]

            r_poll = self.client.get(f"/api/v1/payments/intents/{take_id}/status")
            self.assertEqual(r_poll.status_code, status.HTTP_200_OK)
            self.assertEqual(r_poll.json()["status"], PaymentStatus.PAID.value)
            polled_intent = PaymentIntentModel.objects.get(id=take_id)
            self.assertTrue(bool(polled_intent.cart_snapshot.get("is_takeaway")))

            # Placing order with the polled PAID intent persists is_takeaway=True
            r_order = self.client.post(
                "/api/v1/orders/",
                {
                    "canteen_id": str(self.canteen.id),
                    "pickup_time": "12:30",
                    "is_takeaway": True,
                    "idempotency_key": str(uuid.uuid4()),
                    "payment_intent_id": take_id,
                    "items": [{"menu_item_id": str(self.menu_item.id), "quantity": 1}],
                },
                format="json",
            )
            self.assertEqual(r_order.status_code, status.HTTP_201_CREATED)
            self.assertTrue(r_order.json()["is_takeaway"])
            self.assertTrue(PublicOrder.objects.get(id=r_order.json()["id"]).is_takeaway)
