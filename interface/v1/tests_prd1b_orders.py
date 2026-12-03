"""Unit and API integration tests for PRD 1B Order Placement, Active Orders, and Cancel."""

from __future__ import annotations

import unittest
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import jwt
from django.db import connection
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from application.orders.place_order import PlaceOrderCommand, PlaceOrderItemInput
from domain.accounts.strikes import UserSuspendedException
from domain.orders.state_machine import (
    InvalidOrderTransitionException,
    PricedOrderLine,
    compute_order_tax_and_total,
    validate_order_transition,
)
from infrastructure.persistence.models import (
    PublicCanteen,
    PublicCanteenTaxConfig,
    PublicConsumerMenuItem,
    PublicConsumerOrder,
    PublicInvProduct,
    PublicInvTransaction,
    PublicLunchSlotConfig,
    PublicProfile,
    PublicTenant,
    PublicUserNotification,
)
from interface.v1.container import build_prd1b_order_use_cases

TEST_JWT_SECRET = "test-only-hs256-secret-32-bytes-minimum!"


def _make_jwt(user_id) -> str:
    now = datetime.now(tz=UTC)
    payload = {
        "sub": str(user_id),
        "email": "student@skiptray.com",
        "aud": "authenticated",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=30)).timestamp()),
    }
    return jwt.encode(payload, TEST_JWT_SECRET, algorithm="HS256")


class OrderStateMachineAndTaxTests(unittest.TestCase):
    def test_consumer_cancel_transition_rules(self) -> None:
        validate_order_transition("PLACED", "CANCELLED", actor_scope="CONSUMER")
        with self.assertRaises(InvalidOrderTransitionException) as ctx:
            validate_order_transition("ACCEPTED", "CANCELLED", actor_scope="CONSUMER")
        self.assertEqual(ctx.exception.code, "ORDER_ALREADY_ACCEPTED")

        validate_order_transition("ACCEPTED", "PREPARING", actor_scope="STAFF")
        validate_order_transition("READY", "NO_SHOW", actor_scope="ADMIN")

    def test_tax_calculation_inclusive_and_exclusive(self) -> None:
        lines = [
            PricedOrderLine(
                unit_price=Decimal("105.00"),
                quantity=1,
                gst_rate_percent=None,
            ),
            PricedOrderLine(
                unit_price=Decimal("112.00"),
                quantity=1,
                gst_rate_percent=Decimal("12.00"),
            ),
        ]
        sub, tax, gross = compute_order_tax_and_total(
            lines,
            canteen_gst_rate_percent=Decimal("5.00"),
            is_tax_inclusive=True,
        )
        self.assertEqual(tax, Decimal("17.00"))
        self.assertEqual(sub, Decimal("200.00"))
        self.assertEqual(gross, Decimal("217.00"))


@override_settings(SUPABASE_JWT_SECRET=TEST_JWT_SECRET, SUPABASE_URL="")
class ConsumerOrdersAPITests(APITestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        is_pg = connection.vendor == "postgresql"
        uuid_t = "UUID" if is_pg else "TEXT"
        dt_t = "TIMESTAMPTZ" if is_pg else "TEXT"
        json_t = "JSONB" if is_pg else "TEXT"
        json_arr = "'[]'::jsonb" if is_pg else "'[]'"
        json_obj = "'{}'::jsonb" if is_pg else "'{}'"

        ddls = [
            f"CREATE TABLE IF NOT EXISTS tenants (id {uuid_t} PRIMARY KEY, name TEXT NOT NULL, slug TEXT NOT NULL UNIQUE, is_active BOOLEAN NOT NULL DEFAULT TRUE, created_at {dt_t} NOT NULL, updated_at {dt_t} NOT NULL)",
            f"CREATE TABLE IF NOT EXISTS profiles (id {uuid_t} PRIMARY KEY, name TEXT NOT NULL, id_number TEXT NULL, role TEXT NOT NULL DEFAULT 'STUDENT', strike_count INTEGER NOT NULL DEFAULT 0, suspended_until {dt_t} NULL, tenant_id {uuid_t} NULL, canteen_id {uuid_t} NULL, avatar_url TEXT NULL, must_change_password BOOLEAN NOT NULL DEFAULT FALSE)",
            f"CREATE TABLE IF NOT EXISTS canteens (id {uuid_t} PRIMARY KEY, tenant_id {uuid_t} NOT NULL, name TEXT NOT NULL, is_active BOOLEAN NOT NULL DEFAULT TRUE)",
            f"CREATE TABLE IF NOT EXISTS inv_products (id {uuid_t} PRIMARY KEY, tenant_id {uuid_t} NOT NULL, canteen_id {uuid_t} NULL, product_name TEXT NOT NULL, category TEXT NULL, product_type TEXT NOT NULL, sku TEXT NULL, purchase_price NUMERIC NULL, selling_price NUMERIC NOT NULL, current_stock NUMERIC DEFAULT 0, min_stock NUMERIC DEFAULT 0, expiry_date DATE NULL, created_at {dt_t} NOT NULL, updated_at {dt_t} NOT NULL)",
            f"CREATE TABLE IF NOT EXISTS inv_transactions (id {uuid_t} PRIMARY KEY, tenant_id {uuid_t} NOT NULL, canteen_id {uuid_t} NULL, product_id {uuid_t} NOT NULL, transaction_type TEXT NOT NULL, quantity NUMERIC NOT NULL, reference_id {uuid_t} NULL, notes TEXT NULL, created_by {uuid_t} NULL, created_at {dt_t} NOT NULL)",
            f"CREATE TABLE IF NOT EXISTS menu_items (id {uuid_t} PRIMARY KEY, tenant_id {uuid_t} NOT NULL, canteen_id {uuid_t} NOT NULL, name TEXT NOT NULL, veg_non_veg TEXT NOT NULL, is_sold_out BOOLEAN NOT NULL DEFAULT FALSE, price NUMERIC NOT NULL DEFAULT 0, prep_time_minutes INTEGER DEFAULT 10, category TEXT DEFAULT 'Meals', gst_rate_percent NUMERIC NULL, hsn_code TEXT DEFAULT '996331', is_special BOOLEAN NOT NULL DEFAULT FALSE, special_tag TEXT NULL, special_expires_at {dt_t} NULL, inv_product_id {uuid_t} NULL, created_at {dt_t} NOT NULL, updated_at {dt_t} NOT NULL)",
            f"CREATE TABLE IF NOT EXISTS canteen_tax_configs (id {uuid_t} PRIMARY KEY, tenant_id {uuid_t} NOT NULL, canteen_id {uuid_t} NOT NULL UNIQUE, gst_rate_percent NUMERIC NOT NULL DEFAULT 5.00, is_tax_inclusive BOOLEAN NOT NULL DEFAULT TRUE, gstin TEXT NULL, updated_at {dt_t} NOT NULL)",
            f"CREATE TABLE IF NOT EXISTS lunch_slot_configs (id {uuid_t} PRIMARY KEY, canteen_id {uuid_t} UNIQUE, tenant_id {uuid_t}, service_start_time TEXT NOT NULL, service_end_time TEXT NOT NULL, slot_duration_minutes INTEGER NOT NULL, min_notice_minutes INTEGER NOT NULL, is_lunch_enabled BOOLEAN NOT NULL, is_sunday_closed BOOLEAN NOT NULL, disabled_slots {json_t} NOT NULL DEFAULT {json_arr}, slot_capacities {json_t} NOT NULL DEFAULT {json_obj}, custom_slots {json_t} NOT NULL DEFAULT {json_arr}, default_prep_time_minutes INTEGER, max_concurrent_orders INTEGER, order_cutoff_minutes INTEGER, slot_mode TEXT NOT NULL, created_at {dt_t} NOT NULL, updated_at {dt_t} NOT NULL)",
            f"CREATE TABLE IF NOT EXISTS canteen_daily_sequences (canteen_id {uuid_t} NOT NULL, seq_date DATE NOT NULL, last_value INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (canteen_id, seq_date))",
            f"CREATE TABLE IF NOT EXISTS orders (id {uuid_t} PRIMARY KEY, tenant_id {uuid_t} NOT NULL, canteen_id {uuid_t} NOT NULL, user_id {uuid_t} NOT NULL, payment_id {uuid_t} NULL, status TEXT NOT NULL, order_number INTEGER NOT NULL, pickup_time TEXT NOT NULL, requested_pickup_time {dt_t} NULL, estimated_prep_duration_minutes INTEGER NULL, planned_prep_start_time {dt_t} NULL, target_ready_by_time {dt_t} NULL, preparation_started_at {dt_t} NULL, accepted_at {dt_t} NULL, ready_at {dt_t} NULL, collected_at {dt_t} NULL, otp_used_at {dt_t} NULL, idempotency_key {uuid_t} UNIQUE NULL, is_takeaway BOOLEAN NULL, is_test BOOLEAN NULL, total_tax_amount NUMERIC NULL, cancellation_reason TEXT NULL, created_at {dt_t} NOT NULL)",
            f"CREATE TABLE IF NOT EXISTS order_items (id {uuid_t} PRIMARY KEY, order_id {uuid_t} NOT NULL, menu_item_id {uuid_t} NOT NULL, quantity INTEGER NOT NULL, unit_price NUMERIC NULL)",
            f"CREATE TABLE IF NOT EXISTS user_notifications (id TEXT PRIMARY KEY, user_id {uuid_t} NOT NULL, order_id {uuid_t} NULL, order_number INTEGER NULL, status TEXT NOT NULL, title TEXT NOT NULL, message TEXT NOT NULL, read BOOLEAN NOT NULL DEFAULT FALSE, created_at {dt_t} NOT NULL)",
        ]
        with connection.cursor() as cursor:
            for ddl in ddls:
                cursor.execute(ddl)

    @classmethod
    def tearDownClass(cls):
        with connection.cursor() as cursor:
            for tbl in (
                "user_notifications",
                "order_items",
                "orders",
                "canteen_daily_sequences",
                "lunch_slot_configs",
                "canteen_tax_configs",
                "menu_items",
                "inv_transactions",
                "inv_products",
                "canteens",
                "profiles",
                "tenants",
            ):
                cursor.execute(f"DROP TABLE IF EXISTS {tbl}")
        super().tearDownClass()

    def setUp(self) -> None:
        self.tenant = PublicTenant.objects.create(
            id=uuid4(), name="Uni One", slug="uni-one", is_active=True
        )
        self.canteen = PublicCanteen.objects.create(
            id=uuid4(), tenant_id=self.tenant.id, name="Central Mess", is_active=True
        )
        self.student = PublicProfile.objects.create(
            id=uuid4(),
            name="Asha",
            role="STUDENT",
            tenant_id=self.tenant.id,
            strike_count=0,
            must_change_password=False,
        )
        self.suspended_student = PublicProfile.objects.create(
            id=uuid4(),
            name="Banned User",
            role="STUDENT",
            tenant_id=self.tenant.id,
            strike_count=3,
            suspended_until=datetime.now(tz=UTC) + timedelta(days=5),
            must_change_password=False,
        )
        self.product = PublicInvProduct.objects.create(
            id=uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            product_name="Samosa Pack",
            product_type="PACKAGED",
            selling_price=Decimal("21.00"),
            current_stock=Decimal(2),
        )
        self.item = PublicConsumerMenuItem.objects.create(
            id=uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            name="Samosa",
            veg_non_veg="VEG",
            price=Decimal("21.00"),
            prep_time_minutes=10,
            inv_product_id=self.product.id,
            is_sold_out=False,
        )
        PublicCanteenTaxConfig.objects.create(
            id=uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            gst_rate_percent=Decimal("5.00"),
            is_tax_inclusive=True,
        )
        PublicLunchSlotConfig.objects.create(
            id=uuid4(),
            canteen_id=self.canteen.id,
            tenant_id=self.tenant.id,
            service_start_time="12:00",
            service_end_time="13:00",
            slot_duration_minutes=15,
            min_notice_minutes=15,
            is_lunch_enabled=True,
            is_sunday_closed=False,
            disabled_slots=[],
            slot_capacities={"12:00": 5},
            custom_slots=[],
            default_prep_time_minutes=10,
            max_concurrent_orders=10,
            order_cutoff_minutes=10,
            slot_mode="FIXED",
        )
        self.future_pickup = datetime(2099, 1, 5, 12, 0, tzinfo=UTC)

    def _auth(self, user_id) -> dict[str, str]:
        return {"HTTP_AUTHORIZATION": f"Bearer {_make_jwt(user_id)}"}

    def test_place_order_idempotency_stock_deduct_auto_sold_out_and_cancel(
        self,
    ) -> None:
        idem_key = str(uuid4())
        payload = {
            "canteen_id": str(self.canteen.id),
            "pickup_time": "12:00",
            "requested_pickup_time": self.future_pickup.isoformat(),
            "is_takeaway": True,
            "idempotency_key": idem_key,
            "items": [{"menu_item_id": str(self.item.id), "quantity": 2}],
        }

        # Suspended student blocked at auth layer (401) and at PlaceOrder StrikePolicy (403 USER_SUSPENDED)
        ban_res = self.client.post(
            "/api/v1/orders/",
            payload,
            format="json",
            **self._auth(self.suspended_student.id),
        )
        self.assertEqual(ban_res.status_code, status.HTTP_401_UNAUTHORIZED)

        with self.assertRaises(UserSuspendedException) as suspend_ctx:
            build_prd1b_order_use_cases()["place_order"].execute(
                PlaceOrderCommand(
                    user_id=self.suspended_student.id,
                    tenant_id=self.tenant.id,
                    canteen_id=self.canteen.id,
                    pickup_time="12:00",
                    requested_pickup_time=self.future_pickup,
                    is_takeaway=True,
                    idempotency_key=uuid4(),
                    items=[PlaceOrderItemInput(menu_item_id=self.item.id, quantity=1)],
                )
            )
        self.assertEqual(suspend_ctx.exception.http_status, 403)
        self.assertEqual(suspend_ctx.exception.code, "USER_SUSPENDED")

        # Valid order placement drains stock 2 -> 0 and marks menu item sold out
        res = self.client.post(
            "/api/v1/orders/", payload, format="json", **self._auth(self.student.id)
        )
        self.assertEqual(res.status_code, status.HTTP_201_CREATED)
        order_body = res.json()
        self.assertEqual(order_body["status"], "PLACED")
        self.assertEqual(order_body["order_number"], 1)
        self.assertEqual(order_body["total_tax_amount"], "2.00")

        self.product.refresh_from_db()
        self.item.refresh_from_db()
        self.assertEqual(self.product.current_stock, Decimal(0))
        self.assertTrue(self.item.is_sold_out)
        self.assertTrue(
            PublicInvTransaction.objects.filter(
                product_id=self.product.id, transaction_type="SALE"
            ).exists()
        )
        self.assertTrue(
            PublicUserNotification.objects.filter(
                user_id=self.student.id, status="PLACED"
            ).exists()
        )

        # Idempotency replay returns same order without double-charging stock
        replay = self.client.post(
            "/api/v1/orders/", payload, format="json", **self._auth(self.student.id)
        )
        self.assertEqual(replay.status_code, status.HTTP_201_CREATED)
        self.assertEqual(replay.json()["id"], order_body["id"])

        # Active orders endpoint lists the order
        active_res = self.client.get(
            "/api/v1/orders/active", **self._auth(self.student.id)
        )
        self.assertEqual(active_res.status_code, status.HTTP_200_OK)
        self.assertEqual(len(active_res.json()["results"]), 1)

        # Cancelling restores stock 0 -> 2 and clears auto sold-out
        cancel_res = self.client.post(
            f"/api/v1/orders/{order_body['id']}/cancel",
            {"cancellation_reason": "Changed my mind"},
            format="json",
            **self._auth(self.student.id),
        )
        self.assertEqual(cancel_res.status_code, status.HTTP_200_OK)
        self.assertEqual(cancel_res.json()["status"], "CANCELLED")
        self.product.refresh_from_db()
        self.item.refresh_from_db()
        self.assertEqual(self.product.current_stock, Decimal(2))
        self.assertFalse(self.item.is_sold_out)

        # Active orders is now empty
        active_after = self.client.get(
            "/api/v1/orders/active", **self._auth(self.student.id)
        )
        self.assertEqual(len(active_after.json()["results"]), 0)

    def test_cancel_accepted_order_rejected_with_409(self) -> None:
        order = PublicConsumerOrder.objects.create(
            id=uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            user_id=self.student.id,
            status="ACCEPTED",
            order_number=99,
            pickup_time="12:00",
        )
        res = self.client.post(
            f"/api/v1/orders/{order.id}/cancel",
            {},
            format="json",
            **self._auth(self.student.id),
        )
        self.assertEqual(res.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(res.json()["code"], "ORDER_ALREADY_ACCEPTED")
