"""API integration tests for PRD 2B Staff Kitchen Queue, Transitions, and Delay Broadcast."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import jwt
from django.db import connection
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from infrastructure.persistence.models import (
    PublicCanteen,
    PublicConsumerMenuItem,
    PublicConsumerOrder,
    PublicInvProduct,
    PublicOrderDelayLog,
    PublicOrderItem,
    PublicProfile,
    PublicTenant,
    PublicUserNotification,
)

TEST_JWT_SECRET = "test-only-hs256-secret-32-bytes-minimum!"


def _make_jwt(user_id) -> str:
    now = datetime.now(tz=UTC)
    payload = {
        "sub": str(user_id),
        "email": "staff@skiptray.com",
        "aud": "authenticated",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=30)).timestamp()),
    }
    return jwt.encode(payload, TEST_JWT_SECRET, algorithm="HS256")


@override_settings(SUPABASE_JWT_SECRET=TEST_JWT_SECRET, SUPABASE_URL="")
class KitchenQueueAndTransitionsAPITests(APITestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        is_pg = connection.vendor == "postgresql"
        uuid_t = "UUID" if is_pg else "TEXT"
        dt_t = "TIMESTAMPTZ" if is_pg else "TEXT"

        ddls = [
            f"CREATE TABLE IF NOT EXISTS tenants (id {uuid_t} PRIMARY KEY, name TEXT NOT NULL, slug TEXT NOT NULL UNIQUE, is_active BOOLEAN NOT NULL DEFAULT TRUE, created_at {dt_t} NOT NULL, updated_at {dt_t} NOT NULL)",
            f"CREATE TABLE IF NOT EXISTS profiles (id {uuid_t} PRIMARY KEY, name TEXT NOT NULL, id_number TEXT NULL, role TEXT NOT NULL DEFAULT 'STUDENT', strike_count INTEGER NOT NULL DEFAULT 0, suspended_until {dt_t} NULL, tenant_id {uuid_t} NULL, canteen_id {uuid_t} NULL, avatar_url TEXT NULL, must_change_password BOOLEAN NOT NULL DEFAULT FALSE)",
            f"CREATE TABLE IF NOT EXISTS canteens (id {uuid_t} PRIMARY KEY, tenant_id {uuid_t} NOT NULL, name TEXT NOT NULL, is_active BOOLEAN NOT NULL DEFAULT TRUE)",
            f"CREATE TABLE IF NOT EXISTS inv_products (id {uuid_t} PRIMARY KEY, tenant_id {uuid_t} NOT NULL, canteen_id {uuid_t} NULL, product_name TEXT NOT NULL, category TEXT NULL, product_type TEXT NOT NULL, sku TEXT NULL, purchase_price NUMERIC NULL, selling_price NUMERIC NOT NULL, current_stock NUMERIC DEFAULT 0, min_stock NUMERIC DEFAULT 0, expiry_date DATE NULL, created_at {dt_t} NOT NULL, updated_at {dt_t} NOT NULL)",
            f"CREATE TABLE IF NOT EXISTS inv_transactions (id {uuid_t} PRIMARY KEY, tenant_id {uuid_t} NOT NULL, canteen_id {uuid_t} NULL, product_id {uuid_t} NOT NULL, transaction_type TEXT NOT NULL, quantity NUMERIC NOT NULL, reference_id {uuid_t} NULL, notes TEXT NULL, created_by {uuid_t} NULL, created_at {dt_t} NOT NULL)",
            f"CREATE TABLE IF NOT EXISTS menu_items (id {uuid_t} PRIMARY KEY, tenant_id {uuid_t} NOT NULL, canteen_id {uuid_t} NOT NULL, name TEXT NOT NULL, veg_non_veg TEXT NOT NULL, is_sold_out BOOLEAN NOT NULL DEFAULT FALSE, price NUMERIC NOT NULL DEFAULT 0, prep_time_minutes INTEGER DEFAULT 10, category TEXT DEFAULT 'Meals', gst_rate_percent NUMERIC NULL, hsn_code TEXT DEFAULT '996331', is_special BOOLEAN NOT NULL DEFAULT FALSE, special_tag TEXT NULL, special_expires_at {dt_t} NULL, inv_product_id {uuid_t} NULL, created_at {dt_t} NOT NULL, updated_at {dt_t} NOT NULL)",
            f"CREATE TABLE IF NOT EXISTS orders (id {uuid_t} PRIMARY KEY, tenant_id {uuid_t} NOT NULL, canteen_id {uuid_t} NOT NULL, user_id {uuid_t} NOT NULL, payment_id {uuid_t} NULL, status TEXT NOT NULL, order_number INTEGER NOT NULL, pickup_time TEXT NOT NULL, requested_pickup_time {dt_t} NULL, estimated_prep_duration_minutes INTEGER NULL, planned_prep_start_time {dt_t} NULL, target_ready_by_time {dt_t} NULL, preparation_started_at {dt_t} NULL, accepted_at {dt_t} NULL, ready_at {dt_t} NULL, collected_at {dt_t} NULL, otp_used_at {dt_t} NULL, idempotency_key {uuid_t} UNIQUE NULL, is_takeaway BOOLEAN NULL, is_test BOOLEAN NULL, total_tax_amount NUMERIC NULL, cancellation_reason TEXT NULL, created_at {dt_t} NOT NULL)",
            f"CREATE TABLE IF NOT EXISTS order_items (id {uuid_t} PRIMARY KEY, order_id {uuid_t} NOT NULL, menu_item_id {uuid_t} NOT NULL, quantity INTEGER NOT NULL, unit_price NUMERIC NULL)",
            f"CREATE TABLE IF NOT EXISTS user_notifications (id TEXT PRIMARY KEY, user_id {uuid_t} NOT NULL, order_id {uuid_t} NULL, order_number INTEGER NULL, status TEXT NOT NULL, title TEXT NOT NULL, message TEXT NOT NULL, read BOOLEAN NOT NULL DEFAULT FALSE, created_at {dt_t} NOT NULL)",
            f"CREATE TABLE IF NOT EXISTS order_delay_logs (id {uuid_t} PRIMARY KEY, tenant_id {uuid_t} NOT NULL, canteen_id {uuid_t} NOT NULL, slot_label TEXT NOT NULL, delay_minutes INTEGER NOT NULL, reason TEXT NOT NULL, affected_orders_count INTEGER NOT NULL DEFAULT 0, broadcast_by {uuid_t} NOT NULL, created_at {dt_t} NOT NULL)",
        ]
        with connection.cursor() as cursor:
            for ddl in ddls:
                cursor.execute(ddl)

    @classmethod
    def tearDownClass(cls):
        with connection.cursor() as cursor:
            for tbl in (
                "order_delay_logs",
                "user_notifications",
                "order_items",
                "orders",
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
        self.now = datetime.now(tz=UTC)
        self.tenant = PublicTenant.objects.create(
            id=uuid4(), name="Uni One", slug="uni-one", is_active=True
        )
        self.canteen = PublicCanteen.objects.create(
            id=uuid4(), tenant_id=self.tenant.id, name="Central Mess", is_active=True
        )
        self.staff = PublicProfile.objects.create(
            id=uuid4(),
            name="Kitchen Staff",
            role="STAFF",
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            must_change_password=False,
        )
        self.student = PublicProfile.objects.create(
            id=uuid4(),
            name="Asha",
            role="STUDENT",
            tenant_id=self.tenant.id,
            must_change_password=False,
        )
        self.product = PublicInvProduct.objects.create(
            id=uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            product_name="Juice",
            product_type="BEVERAGE",
            selling_price=Decimal("40.00"),
            current_stock=Decimal(0),
        )
        self.item = PublicConsumerMenuItem.objects.create(
            id=uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            name="Mango Juice",
            veg_non_veg="VEG",
            price=Decimal("40.00"),
            is_sold_out=True,
            inv_product_id=self.product.id,
        )
        self.order = PublicConsumerOrder.objects.create(
            id=uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            user_id=self.student.id,
            status="PLACED",
            order_number=1,
            pickup_time="12:30",
            target_ready_by_time=self.now + timedelta(minutes=20),
        )
        PublicOrderItem.objects.create(
            id=uuid4(),
            order_id=self.order.id,
            menu_item_id=self.item.id,
            quantity=3,
            unit_price=Decimal("40.00"),
        )

    def _auth(self, user_id) -> dict[str, str]:
        return {"HTTP_AUTHORIZATION": f"Bearer {_make_jwt(user_id)}"}

    def test_kitchen_queue_and_lifecycle_transitions(self) -> None:
        # Student cannot access kitchen queue
        forbidden = self.client.get(
            "/api/v1/orders/kitchen-queue", **self._auth(self.student.id)
        )
        self.assertEqual(forbidden.status_code, status.HTTP_403_FORBIDDEN)

        q = self.client.get("/api/v1/orders/kitchen-queue", **self._auth(self.staff.id))
        self.assertEqual(q.status_code, status.HTTP_200_OK)
        self.assertEqual(len(q.json()["results"]), 1)

        # Invalid jump PLACED -> READY rejected
        bad = self.client.post(
            f"/api/v1/orders/{self.order.id}/mark-ready",
            {},
            format="json",
            **self._auth(self.staff.id),
        )
        self.assertEqual(bad.status_code, status.HTTP_409_CONFLICT)

        # Accept -> Start Prep -> Mark Ready
        r1 = self.client.post(
            f"/api/v1/orders/{self.order.id}/accept",
            {},
            format="json",
            **self._auth(self.staff.id),
        )
        self.assertEqual(r1.status_code, status.HTTP_200_OK)
        self.assertEqual(r1.json()["status"], "ACCEPTED")

        r2 = self.client.post(
            f"/api/v1/orders/{self.order.id}/start-prep",
            {},
            format="json",
            **self._auth(self.staff.id),
        )
        self.assertEqual(r2.status_code, status.HTTP_200_OK)
        self.assertEqual(r2.json()["status"], "PREPARING")

        r3 = self.client.post(
            f"/api/v1/orders/{self.order.id}/mark-ready",
            {},
            format="json",
            **self._auth(self.staff.id),
        )
        self.assertEqual(r3.status_code, status.HTTP_200_OK)
        self.assertEqual(r3.json()["status"], "READY")

    def test_reject_restores_stock_and_broadcast_delay_updates_orders(self) -> None:
        # Broadcast 10-min delay on slot 12:30 before rejecting
        delay_res = self.client.post(
            "/api/v1/orders/broadcast-delay",
            {
                "slot_label": "12:30",
                "delay_minutes": 10,
                "reason": "Fryer maintenance",
            },
            format="json",
            **self._auth(self.staff.id),
        )
        self.assertEqual(delay_res.status_code, status.HTTP_200_OK)
        self.assertEqual(delay_res.json()["affected_orders_count"], 1)
        self.assertEqual(PublicOrderDelayLog.objects.count(), 1)
        self.assertTrue(
            PublicUserNotification.objects.filter(
                user_id=self.student.id, order_id=self.order.id
            ).exists()
        )

        # Reject PLACED order -> restores stock 0 -> 3 and unmarks sold-out
        rej_res = self.client.post(
            f"/api/v1/orders/{self.order.id}/reject",
            {"reason": "Equipment fault"},
            format="json",
            **self._auth(self.staff.id),
        )
        self.assertEqual(rej_res.status_code, status.HTTP_200_OK)
        self.assertEqual(rej_res.json()["status"], "REJECTED")
        self.product.refresh_from_db()
        self.item.refresh_from_db()
        self.assertEqual(self.product.current_stock, Decimal(3))
        self.assertFalse(self.item.is_sold_out)
