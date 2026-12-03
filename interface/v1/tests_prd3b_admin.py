"""Unit and API integration tests for PRD 3B Canteen Administration Backend."""

from __future__ import annotations

import unittest
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

import jwt
from django.db import connection
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from domain.canteens.inventory_rules import (
    InsufficientStockException,
    compute_stock_movement,
)
from domain.canteens.menu_rules import validate_menu_item_fields
from domain.canteens.scheduling import LunchSlotConfigData, validate_schedule_config
from domain.canteens.tax_rules import validate_tax_config
from domain.common.exceptions import ValidationDomainException
from infrastructure.persistence.models import (
    PublicAdminProvisioningAuditLog,
    PublicCanteen,
    PublicConsumerMenuItem,
    PublicConsumerOrder,
    PublicItemReview,
    PublicProfile,
    PublicStrikeAudit,
    PublicTenant,
    PublicUserNotification,
)
from interface.v1.tests import FakeSupabaseGateway

TEST_JWT_SECRET = "test-only-hs256-secret-32-bytes-minimum!"


def _make_jwt(user_id) -> str:
    now = datetime.now(tz=UTC)
    payload = {
        "sub": str(user_id),
        "email": "canteen_admin@skiptray.com",
        "aud": "authenticated",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=30)).timestamp()),
    }
    return jwt.encode(payload, TEST_JWT_SECRET, algorithm="HS256")


class CanteenAdminDomainRulesTests(unittest.TestCase):
    def test_menu_tax_inventory_and_schedule_invariants(self) -> None:
        item = validate_menu_item_fields(
            name="Idli Sambar",
            price="35.50",
            veg_non_veg="VEG",
            prep_time_minutes=12,
        )
        self.assertEqual(item.price, Decimal("35.50"))

        with self.assertRaises(ValidationDomainException):
            validate_menu_item_fields(
                name="Bad", price="-1", veg_non_veg="VEG", prep_time_minutes=10
            )
        with self.assertRaises(ValidationDomainException):
            validate_menu_item_fields(
                name="Too Slow", price="10", veg_non_veg="VEG", prep_time_minutes=121
            )

        tax = validate_tax_config(
            gst_rate_percent="18.00", is_tax_inclusive=False, gstin="29ABC"
        )
        self.assertEqual(tax.gst_rate_percent, Decimal("18.00"))
        with self.assertRaises(ValidationDomainException):
            validate_tax_config(gst_rate_percent="29.00")

        db_type, delta, new_stock, sold_out = compute_stock_movement(
            current_stock=Decimal("5.00"),
            transaction_type="WASTAGE",
            quantity=5,
        )
        self.assertEqual(
            (db_type, delta, new_stock, sold_out),
            ("WASTE", Decimal("-5.00"), Decimal("0.00"), True),
        )

        with self.assertRaises(InsufficientStockException):
            compute_stock_movement(
                current_stock=Decimal("2.00"),
                transaction_type="WASTAGE",
                quantity=3,
            )

        with self.assertRaises(ValidationDomainException):
            validate_schedule_config(
                LunchSlotConfigData(
                    slot_mode="CUSTOM",
                    custom_slots=("12:00-12:30", "12:15-12:45"),
                )
            )


@override_settings(SUPABASE_JWT_SECRET=TEST_JWT_SECRET, SUPABASE_URL="")
class CanteenAdminAPITests(APITestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        is_pg = connection.vendor == "postgresql"
        uuid_t = "UUID" if is_pg else "TEXT"
        dt_t = "TIMESTAMPTZ" if is_pg else "TEXT"
        inet_t = "INET" if is_pg else "TEXT"
        json_t = "JSONB" if is_pg else "TEXT"
        json_arr = "'[]'::jsonb" if is_pg else "'[]'"
        json_obj = "'{}'::jsonb" if is_pg else "'{}'"

        ddls = [
            f"CREATE TABLE IF NOT EXISTS tenants (id {uuid_t} PRIMARY KEY, name TEXT NOT NULL, slug TEXT NOT NULL UNIQUE, is_active BOOLEAN NOT NULL DEFAULT TRUE, created_at {dt_t} NOT NULL, updated_at {dt_t} NOT NULL)",
            f"CREATE TABLE IF NOT EXISTS profiles (id {uuid_t} PRIMARY KEY, name TEXT NOT NULL, id_number TEXT NULL, role TEXT NOT NULL DEFAULT 'STUDENT', strike_count INTEGER NOT NULL DEFAULT 0, suspended_until {dt_t} NULL, tenant_id {uuid_t} NULL, canteen_id {uuid_t} NULL, avatar_url TEXT NULL, must_change_password BOOLEAN NOT NULL DEFAULT FALSE)",
            f"CREATE TABLE IF NOT EXISTS canteens (id {uuid_t} PRIMARY KEY, tenant_id {uuid_t} NOT NULL, name TEXT NOT NULL, is_active BOOLEAN NOT NULL DEFAULT TRUE)",
            f"CREATE TABLE IF NOT EXISTS inv_products (id {uuid_t} PRIMARY KEY, tenant_id {uuid_t} NOT NULL, canteen_id {uuid_t} NULL, product_name TEXT NOT NULL, category TEXT NULL, product_type TEXT NOT NULL, sku TEXT NULL, purchase_price NUMERIC NULL, selling_price NUMERIC NOT NULL, current_stock NUMERIC DEFAULT 0, min_stock NUMERIC DEFAULT 0, expiry_date DATE NULL, created_at {dt_t} NOT NULL, updated_at {dt_t} NOT NULL)",
            f"CREATE TABLE IF NOT EXISTS inv_transactions (id {uuid_t} PRIMARY KEY, tenant_id {uuid_t} NOT NULL, canteen_id {uuid_t} NULL, product_id {uuid_t} NOT NULL, transaction_type TEXT NOT NULL, quantity NUMERIC NOT NULL, reference_id {uuid_t} NULL, notes TEXT NULL, created_by {uuid_t} NULL, created_at {dt_t} NOT NULL)",
            f"CREATE TABLE IF NOT EXISTS inv_daily_food (id {uuid_t} PRIMARY KEY, tenant_id {uuid_t} NOT NULL, canteen_id {uuid_t} NULL, product_id {uuid_t} NOT NULL, record_date DATE NOT NULL, opening_quantity NUMERIC NOT NULL DEFAULT 0, sold_quantity NUMERIC NOT NULL DEFAULT 0, wasted_quantity NUMERIC NOT NULL DEFAULT 0, created_by {uuid_t} NULL, created_at {dt_t} NOT NULL, updated_at {dt_t} NOT NULL)",
            f"CREATE TABLE IF NOT EXISTS menu_items (id {uuid_t} PRIMARY KEY, tenant_id {uuid_t} NOT NULL, canteen_id {uuid_t} NOT NULL, name TEXT NOT NULL, veg_non_veg TEXT NOT NULL, is_sold_out BOOLEAN NOT NULL DEFAULT FALSE, price NUMERIC NOT NULL DEFAULT 0, prep_time_minutes INTEGER DEFAULT 10, category TEXT DEFAULT 'Meals', gst_rate_percent NUMERIC NULL, hsn_code TEXT DEFAULT '996331', is_special BOOLEAN NOT NULL DEFAULT FALSE, special_tag TEXT NULL, special_expires_at {dt_t} NULL, inv_product_id {uuid_t} NULL, created_at {dt_t} NOT NULL, updated_at {dt_t} NOT NULL)",
            f"CREATE TABLE IF NOT EXISTS canteen_tax_configs (id {uuid_t} PRIMARY KEY, tenant_id {uuid_t} NOT NULL, canteen_id {uuid_t} NOT NULL UNIQUE, gst_rate_percent NUMERIC NOT NULL DEFAULT 5.00, is_tax_inclusive BOOLEAN NOT NULL DEFAULT TRUE, gstin TEXT NULL, updated_at {dt_t} NOT NULL)",
            f"CREATE TABLE IF NOT EXISTS lunch_slot_configs (id {uuid_t} PRIMARY KEY, canteen_id {uuid_t} UNIQUE, tenant_id {uuid_t}, service_start_time TEXT NOT NULL, service_end_time TEXT NOT NULL, slot_duration_minutes INTEGER NOT NULL, min_notice_minutes INTEGER NOT NULL, is_lunch_enabled BOOLEAN NOT NULL, is_sunday_closed BOOLEAN NOT NULL, disabled_slots {json_t} NOT NULL DEFAULT {json_arr}, slot_capacities {json_t} NOT NULL DEFAULT {json_obj}, custom_slots {json_t} NOT NULL DEFAULT {json_arr}, default_prep_time_minutes INTEGER, max_concurrent_orders INTEGER, order_cutoff_minutes INTEGER, slot_mode TEXT NOT NULL, created_at {dt_t} NOT NULL, updated_at {dt_t} NOT NULL)",
            f"CREATE TABLE IF NOT EXISTS orders (id {uuid_t} PRIMARY KEY, tenant_id {uuid_t} NOT NULL, canteen_id {uuid_t} NOT NULL, user_id {uuid_t} NOT NULL, payment_id {uuid_t} NULL, status TEXT NOT NULL, order_number INTEGER NOT NULL, pickup_time TEXT NOT NULL, requested_pickup_time {dt_t} NULL, estimated_prep_duration_minutes INTEGER NULL, planned_prep_start_time {dt_t} NULL, target_ready_by_time {dt_t} NULL, preparation_started_at {dt_t} NULL, accepted_at {dt_t} NULL, ready_at {dt_t} NULL, collected_at {dt_t} NULL, otp_used_at {dt_t} NULL, idempotency_key {uuid_t} UNIQUE NULL, is_takeaway BOOLEAN NULL, is_test BOOLEAN NULL, total_tax_amount NUMERIC NULL, cancellation_reason TEXT NULL, created_at {dt_t} NOT NULL)",
            f"CREATE TABLE IF NOT EXISTS order_items (id {uuid_t} PRIMARY KEY, order_id {uuid_t} NOT NULL, menu_item_id {uuid_t} NOT NULL, quantity INTEGER NOT NULL, unit_price NUMERIC NULL)",
            f"CREATE TABLE IF NOT EXISTS item_reviews (id {uuid_t} PRIMARY KEY, tenant_id {uuid_t} NOT NULL, order_id {uuid_t} NOT NULL, menu_item_id {uuid_t} NOT NULL, user_id {uuid_t} NOT NULL, rating INTEGER NOT NULL, feedback_text TEXT NULL, admin_reply TEXT NULL, created_at {dt_t} NOT NULL)",
            f"CREATE TABLE IF NOT EXISTS strike_audit (id {uuid_t} PRIMARY KEY, tenant_id {uuid_t} NOT NULL, actor_id {uuid_t} NOT NULL, student_id {uuid_t} NOT NULL, order_id {uuid_t} NULL, action TEXT NOT NULL, strikes_before INTEGER, strikes_after INTEGER, suspended_until_after {dt_t} NULL, created_at {dt_t} NOT NULL)",
            f"CREATE TABLE IF NOT EXISTS admin_provisioning_audit_log (id {uuid_t} PRIMARY KEY, tenant_id {uuid_t} NOT NULL, actor_id {uuid_t} NOT NULL, target_user_id {uuid_t} NULL, canteen_id {uuid_t} NULL, action TEXT NOT NULL, target_role TEXT NULL, ip_address {inet_t} NULL, metadata {json_t} NOT NULL DEFAULT {json_obj}, created_at {dt_t} NOT NULL)",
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
                "admin_provisioning_audit_log",
                "strike_audit",
                "item_reviews",
                "order_items",
                "orders",
                "lunch_slot_configs",
                "canteen_tax_configs",
                "menu_items",
                "inv_daily_food",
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
        self.other_canteen = PublicCanteen.objects.create(
            id=uuid4(), tenant_id=self.tenant.id, name="South Cafe", is_active=True
        )
        self.admin = PublicProfile.objects.create(
            id=uuid4(),
            name="Canteen Admin",
            role="CANTEEN_ADMIN",
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            must_change_password=False,
        )
        self.student = PublicProfile.objects.create(
            id=uuid4(),
            name="Student",
            role="STUDENT",
            strike_count=2,
            tenant_id=self.tenant.id,
            must_change_password=False,
        )

    def _auth(self, user_id) -> dict[str, str]:
        return {"HTTP_AUTHORIZATION": f"Bearer {_make_jwt(user_id)}"}

    def test_inventory_menu_sync_schedule_and_tax_endpoints(self) -> None:
        # Cross-canteen blocked with 403
        forbidden = self.client.get(
            f"/api/v1/canteens/{self.other_canteen.id}/items",
            **self._auth(self.admin.id),
        )
        self.assertEqual(forbidden.status_code, status.HTTP_403_FORBIDDEN)

        # Create product with stock=2
        prod_res = self.client.post(
            f"/api/v1/canteens/{self.canteen.id}/inventory/products",
            {
                "product_name": "Cold Coffee Bottle",
                "product_type": "BEVERAGE",
                "selling_price": "45.00",
                "current_stock": "2.00",
            },
            format="json",
            **self._auth(self.admin.id),
        )
        self.assertEqual(prod_res.status_code, status.HTTP_201_CREATED)
        prod_id = prod_res.json()["id"]

        # Create linked menu item
        item_res = self.client.post(
            f"/api/v1/canteens/{self.canteen.id}/items",
            {
                "name": "Cold Coffee",
                "price": "45.00",
                "veg_non_veg": "VEG",
                "category": "Beverages",
                "prep_time_minutes": 5,
                "inv_product_id": prod_id,
            },
            format="json",
            **self._auth(self.admin.id),
        )
        self.assertEqual(item_res.status_code, status.HTTP_201_CREATED)
        item_id = item_res.json()["id"]

        # Wastage reduces stock 2 -> 0 and auto-syncs menu_items.is_sold_out=True
        mov_res = self.client.post(
            f"/api/v1/canteens/{self.canteen.id}/inventory/movements",
            {
                "product_id": prod_id,
                "transaction_type": "WASTAGE",
                "quantity": "2.00",
                "notes": "Spilled batch",
            },
            format="json",
            **self._auth(self.admin.id),
        )
        self.assertEqual(mov_res.status_code, status.HTTP_201_CREATED)
        self.assertTrue(mov_res.json()["is_sold_out_synced"])
        self.assertTrue(PublicConsumerMenuItem.objects.get(id=item_id).is_sold_out)

        # Negative stock rejected with 400
        bad_mov = self.client.post(
            f"/api/v1/canteens/{self.canteen.id}/inventory/movements",
            {"product_id": prod_id, "transaction_type": "WASTAGE", "quantity": "1.00"},
            format="json",
            **self._auth(self.admin.id),
        )
        self.assertEqual(bad_mov.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(bad_mov.json()["code"], "INSUFFICIENT_STOCK")

        # Daily food & ledger endpoints
        df_res = self.client.post(
            f"/api/v1/canteens/{self.canteen.id}/inventory/daily-food",
            {
                "product_id": prod_id,
                "record_date": date(2026, 12, 3).isoformat(),
                "opening_quantity": "20.00",
                "wasted_quantity": "2.00",
            },
            format="json",
            **self._auth(self.admin.id),
        )
        self.assertEqual(df_res.status_code, status.HTTP_200_OK)

        ledger_res = self.client.get(
            f"/api/v1/canteens/{self.canteen.id}/inventory/ledger?product_id={prod_id}",
            **self._auth(self.admin.id),
        )
        self.assertEqual(ledger_res.status_code, status.HTTP_200_OK)
        self.assertEqual(ledger_res.json()["total"], 1)

        # Patch & delete menu item
        patch_res = self.client.patch(
            f"/api/v1/canteens/{self.canteen.id}/items/{item_id}",
            {"price": "50.00"},
            format="json",
            **self._auth(self.admin.id),
        )
        self.assertEqual(patch_res.status_code, status.HTTP_200_OK)
        self.assertEqual(patch_res.json()["price"], "50.00")

        del_res = self.client.delete(
            f"/api/v1/canteens/{self.canteen.id}/items/{item_id}",
            **self._auth(self.admin.id),
        )
        self.assertEqual(del_res.status_code, status.HTTP_204_NO_CONTENT)

        # Schedule & tax config PUT/GET
        sched_res = self.client.put(
            f"/api/v1/canteens/{self.canteen.id}/schedule",
            {
                "service_start_time": "11:30",
                "service_end_time": "14:30",
                "slot_duration_minutes": 15,
                "slot_mode": "FIXED",
                "max_concurrent_orders": 20,
            },
            format="json",
            **self._auth(self.admin.id),
        )
        self.assertEqual(sched_res.status_code, status.HTTP_200_OK)

        tax_res = self.client.put(
            f"/api/v1/canteens/{self.canteen.id}/tax-config",
            {
                "gst_rate_percent": "12.00",
                "is_tax_inclusive": False,
                "gstin": "29ABCDE1234F1Z5",
            },
            format="json",
            **self._auth(self.admin.id),
        )
        self.assertEqual(tax_res.status_code, status.HTTP_200_OK)
        self.assertEqual(tax_res.json()["gst_rate_percent"], "12.00")

    def test_staff_provisioning_review_reply_and_no_show_strike(self) -> None:
        fake_gw = FakeSupabaseGateway()
        with patch("interface.v1.container.SupabaseAdminClient", return_value=fake_gw):
            prov_res = self.client.post(
                "/api/v1/accounts/provision-staff",
                {
                    "name": "Counter Helper",
                    "email": "helper@uni.edu",
                    "password": "TempPassword123",
                    "id_number": "STF-01",
                },
                format="json",
                **self._auth(self.admin.id),
            )
        self.assertEqual(prov_res.status_code, status.HTTP_201_CREATED)
        self.assertEqual(prov_res.json()["role"], "STAFF")
        self.assertTrue(prov_res.json()["must_change_password"])
        self.assertTrue(
            PublicAdminProvisioningAuditLog.objects.filter(
                action="STAFF_PROVISIONED"
            ).exists()
        )

        staff_list = self.client.get(
            "/api/v1/accounts/staff", **self._auth(self.admin.id)
        )
        self.assertEqual(staff_list.status_code, status.HTTP_200_OK)
        self.assertEqual(len(staff_list.json()["results"]), 1)

        # Reviews GET & single-reply POST
        item = PublicConsumerMenuItem.objects.create(
            id=uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            name="Poha",
            veg_non_veg="VEG",
            price=Decimal("25.00"),
        )
        old_order = PublicConsumerOrder.objects.create(
            id=uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            user_id=self.student.id,
            status="COLLECTED",
            order_number=1,
            pickup_time="12:00",
        )
        review = PublicItemReview.objects.create(
            id=uuid4(),
            tenant_id=self.tenant.id,
            order_id=old_order.id,
            menu_item_id=item.id,
            user_id=self.student.id,
            rating=4,
            feedback_text="Good portion",
        )
        rev_list = self.client.get(
            "/api/v1/reviews/?unanswered_only=true", **self._auth(self.admin.id)
        )
        self.assertEqual(rev_list.status_code, status.HTTP_200_OK)
        self.assertEqual(len(rev_list.json()["results"]), 1)

        rep_ok = self.client.post(
            f"/api/v1/reviews/{review.id}/reply",
            {"admin_reply": "Thank you for your feedback!"},
            format="json",
            **self._auth(self.admin.id),
        )
        self.assertEqual(rep_ok.status_code, status.HTTP_200_OK)

        rep_dup = self.client.post(
            f"/api/v1/reviews/{review.id}/reply",
            {"admin_reply": "Second reply"},
            format="json",
            **self._auth(self.admin.id),
        )
        self.assertEqual(rep_dup.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(rep_dup.json()["code"], "ALREADY_ANSWERED")

        # No-show before 15-min grace rejected with 409; past 15-min triggers 3rd strike & 7-day suspension
        now = datetime.now(tz=UTC)
        fresh_ready = PublicConsumerOrder.objects.create(
            id=uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            user_id=self.student.id,
            status="READY",
            order_number=2,
            pickup_time="12:30",
            target_ready_by_time=now - timedelta(minutes=5),
        )
        too_early = self.client.post(
            f"/api/v1/orders/{fresh_ready.id}/no-show",
            {},
            format="json",
            **self._auth(self.admin.id),
        )
        self.assertEqual(too_early.status_code, status.HTTP_409_CONFLICT)

        overdue_ready = PublicConsumerOrder.objects.create(
            id=uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            user_id=self.student.id,
            status="READY",
            order_number=3,
            pickup_time="12:00",
            target_ready_by_time=now - timedelta(minutes=20),
        )
        noshow_res = self.client.post(
            f"/api/v1/orders/{overdue_ready.id}/no-show",
            {},
            format="json",
            **self._auth(self.admin.id),
        )
        self.assertEqual(noshow_res.status_code, status.HTTP_200_OK)
        body = noshow_res.json()
        self.assertEqual(body["status"], "NO_SHOW")
        self.assertEqual(body["strikes_before"], 2)
        self.assertEqual(body["strikes_after"], 3)
        self.assertIsNotNone(body["suspended_until_after"])
        self.student.refresh_from_db()
        self.assertEqual(self.student.strike_count, 3)
        self.assertIsNotNone(self.student.suspended_until)
        self.assertTrue(
            PublicStrikeAudit.objects.filter(
                order_id=overdue_ready.id, action="NO_SHOW_STRIKE"
            ).exists()
        )
        self.assertTrue(
            PublicUserNotification.objects.filter(
                user_id=self.student.id, status="NO_SHOW"
            ).exists()
        )
