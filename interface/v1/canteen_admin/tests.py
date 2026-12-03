"""Tests for PRD 3B Canteen Administration Backend (/api/v1/)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone as dt_timezone
from decimal import Decimal
from unittest.mock import patch
import uuid

from django.db import connection
from django.test import override_settings
import jwt
from rest_framework import status
from rest_framework.test import APITestCase

from infrastructure.persistence.models import (
    PublicAdminProvisioningAuditLog,
    PublicCanteen,
    PublicCanteenOrder,
    PublicInvDailyFood,
    PublicInvProduct,
    PublicInvTransaction,
    PublicMenuItem,
    PublicProfile,
    PublicReview,
    PublicStrikeAudit,
    PublicTenant,
    PublicUserNotification,
)
from tenants.models import Tenant

TEST_JWT_SECRET = "test-only-hs256-secret-32-bytes-minimum!"


def _build_3b_ddl(is_postgres: bool) -> list[str]:
    uuid_type = "UUID" if is_postgres else "TEXT"
    dt_type = "TIMESTAMPTZ" if is_postgres else "TEXT"
    json_type = "JSONB" if is_postgres else "TEXT"
    json_default = "'{}'::jsonb" if is_postgres else "'{}'"
    arr_default = "'[]'::jsonb" if is_postgres else "'[]'"

    return [
        f"""
        CREATE TABLE IF NOT EXISTS tenants (
            id {uuid_type} PRIMARY KEY,
            name TEXT NOT NULL,
            slug TEXT NOT NULL UNIQUE,
            is_active BOOLEAN NOT NULL DEFAULT TRUE,
            created_at {dt_type} NOT NULL,
            updated_at {dt_type} NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS profiles (
            id {uuid_type} PRIMARY KEY,
            name TEXT NOT NULL,
            id_number TEXT NULL,
            role TEXT NOT NULL DEFAULT 'STUDENT',
            strike_count INTEGER NOT NULL DEFAULT 0,
            suspended_until {dt_type} NULL,
            tenant_id {uuid_type} NULL,
            canteen_id {uuid_type} NULL,
            avatar_url TEXT NULL,
            must_change_password BOOLEAN NOT NULL DEFAULT FALSE
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS canteens (
            id {uuid_type} PRIMARY KEY,
            tenant_id {uuid_type} NOT NULL,
            name TEXT NOT NULL,
            is_active BOOLEAN NOT NULL DEFAULT TRUE
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS orders (
            id {uuid_type} PRIMARY KEY,
            tenant_id {uuid_type} NOT NULL,
            canteen_id {uuid_type} NOT NULL,
            user_id {uuid_type} NOT NULL,
            status TEXT NOT NULL,
            target_ready_by_time {dt_type} NULL,
            created_at {dt_type} NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS admin_provisioning_audit_log (
            id {uuid_type} PRIMARY KEY,
            tenant_id {uuid_type} NOT NULL,
            actor_id {uuid_type} NOT NULL,
            target_user_id {uuid_type} NULL,
            canteen_id {uuid_type} NULL,
            action TEXT NOT NULL,
            target_role TEXT NULL,
            ip_address TEXT NULL,
            metadata {json_type} NOT NULL DEFAULT {json_default},
            created_at {dt_type} NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS inv_products (
            id {uuid_type} PRIMARY KEY,
            tenant_id {uuid_type} NOT NULL,
            canteen_id {uuid_type} NOT NULL,
            name TEXT NOT NULL,
            unit TEXT NOT NULL DEFAULT 'pcs',
            current_stock NUMERIC(10, 2) NOT NULL DEFAULT 0,
            reorder_level NUMERIC(10, 2) NOT NULL DEFAULT 0,
            created_at {dt_type} NOT NULL,
            updated_at {dt_type} NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS inv_transactions (
            id {uuid_type} PRIMARY KEY,
            tenant_id {uuid_type} NOT NULL,
            canteen_id {uuid_type} NOT NULL,
            product_id {uuid_type} NOT NULL,
            actor_id {uuid_type} NOT NULL,
            movement_type TEXT NOT NULL,
            quantity_delta NUMERIC(10, 2) NOT NULL,
            resulting_stock NUMERIC(10, 2) NOT NULL,
            reason TEXT NOT NULL DEFAULT '',
            created_at {dt_type} NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS inv_daily_food (
            id {uuid_type} PRIMARY KEY,
            tenant_id {uuid_type} NOT NULL,
            canteen_id {uuid_type} NOT NULL,
            item_id {uuid_type} NOT NULL,
            record_date DATE NOT NULL,
            prepared_qty INTEGER NOT NULL DEFAULT 0,
            leftover_qty INTEGER NOT NULL DEFAULT 0,
            notes TEXT NOT NULL DEFAULT '',
            updated_by {uuid_type} NOT NULL,
            updated_at {dt_type} NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS menu_items (
            id {uuid_type} PRIMARY KEY,
            tenant_id {uuid_type} NOT NULL,
            canteen_id {uuid_type} NOT NULL,
            name TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            price NUMERIC(10, 2) NOT NULL,
            veg_non_veg TEXT NOT NULL DEFAULT 'VEG',
            category TEXT NOT NULL,
            prep_time_minutes INTEGER NOT NULL DEFAULT 10,
            gst_rate_percent NUMERIC(5, 2) NOT NULL DEFAULT 5.00,
            hsn_code TEXT NOT NULL DEFAULT '996331',
            inv_product_id {uuid_type} NULL,
            is_sold_out BOOLEAN NOT NULL DEFAULT FALSE,
            is_active BOOLEAN NOT NULL DEFAULT TRUE,
            created_at {dt_type} NOT NULL,
            updated_at {dt_type} NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS lunch_slot_configs (
            id {uuid_type} PRIMARY KEY,
            tenant_id {uuid_type} NOT NULL,
            canteen_id {uuid_type} NOT NULL UNIQUE,
            slot_mode TEXT NOT NULL DEFAULT 'FIXED',
            timezone TEXT NOT NULL DEFAULT 'Asia/Kolkata',
            slots {json_type} NOT NULL DEFAULT {arr_default},
            updated_at {dt_type} NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS canteen_tax_configs (
            id {uuid_type} PRIMARY KEY,
            tenant_id {uuid_type} NOT NULL,
            canteen_id {uuid_type} NOT NULL UNIQUE,
            gst_rate_percent NUMERIC(5, 2) NOT NULL DEFAULT 5.00,
            gstin TEXT NOT NULL DEFAULT '',
            is_tax_inclusive BOOLEAN NOT NULL DEFAULT TRUE,
            updated_at {dt_type} NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS reviews (
            id {uuid_type} PRIMARY KEY,
            tenant_id {uuid_type} NOT NULL,
            canteen_id {uuid_type} NOT NULL,
            order_id {uuid_type} NOT NULL,
            reviewer_id {uuid_type} NOT NULL,
            rating INTEGER NOT NULL,
            comment TEXT NOT NULL DEFAULT '',
            admin_reply TEXT NULL,
            replied_by {uuid_type} NULL,
            replied_at {dt_type} NULL,
            created_at {dt_type} NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS strike_audit (
            id {uuid_type} PRIMARY KEY,
            tenant_id {uuid_type} NOT NULL,
            canteen_id {uuid_type} NOT NULL,
            user_id {uuid_type} NOT NULL,
            order_id {uuid_type} NULL,
            actor_id {uuid_type} NOT NULL,
            action TEXT NOT NULL,
            strike_count_after INTEGER NOT NULL DEFAULT 0,
            reason TEXT NOT NULL DEFAULT '',
            created_at {dt_type} NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS user_notifications (
            id {uuid_type} PRIMARY KEY,
            tenant_id {uuid_type} NOT NULL,
            user_id {uuid_type} NOT NULL,
            order_id {uuid_type} NULL,
            notification_type TEXT NOT NULL,
            title TEXT NOT NULL,
            body TEXT NOT NULL,
            is_read BOOLEAN NOT NULL DEFAULT FALSE,
            created_at {dt_type} NOT NULL
        )
        """,
    ]


@override_settings(
    SUPABASE_JWT_SECRET=TEST_JWT_SECRET,
    SUPABASE_JWKS_URL="",
    SUPABASE_JWT_AUDIENCE="authenticated",
)
class CanteenAdminBackendTests(APITestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        is_postgres = connection.vendor == "postgresql"
        with connection.cursor() as cursor:
            for ddl in _build_3b_ddl(is_postgres):
                cursor.execute(ddl)

    def setUp(self):
        self.tenant = PublicTenant.objects.create(
            id=uuid.uuid4(),
            name="Alpha University",
            slug="alpha",
            is_active=True,
        )
        Tenant.objects.create(
            id=self.tenant.id,
            name="Alpha University",
            slug="alpha",
            is_active=True,
        )
        self.other_tenant = PublicTenant.objects.create(
            id=uuid.uuid4(),
            name="Beta University",
            slug="beta",
            is_active=True,
        )
        Tenant.objects.create(
            id=self.other_tenant.id,
            name="Beta University",
            slug="beta",
            is_active=True,
        )
        self.canteen = PublicCanteen.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            name="Main Canteen",
            is_active=True,
        )
        self.other_canteen = PublicCanteen.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            name="North Canteen",
            is_active=True,
        )
        self.canteen_admin = PublicProfile.objects.create(
            id=uuid.uuid4(),
            name="Canteen Admin",
            role="CANTEEN_ADMIN",
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            must_change_password=False,
        )
        self.must_change_admin = PublicProfile.objects.create(
            id=uuid.uuid4(),
            name="Locked Admin",
            role="CANTEEN_ADMIN",
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            must_change_password=True,
        )
        self.staff_user = PublicProfile.objects.create(
            id=uuid.uuid4(),
            name="Staff User",
            role="STAFF",
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            must_change_password=False,
        )
        self.student = PublicProfile.objects.create(
            id=uuid.uuid4(),
            name="Student One",
            role="STUDENT",
            tenant_id=self.tenant.id,
            strike_count=2,
        )

    def _auth_headers(self, profile: PublicProfile, tenant: PublicTenant | None = None) -> dict:
        now = datetime.now(dt_timezone.utc)
        token = jwt.encode(
            {
                "sub": str(profile.id),
                "email": f"{profile.id}@alpha.edu",
                "aud": "authenticated",
                "iat": int(now.timestamp()),
                "exp": int((now + timedelta(minutes=15)).timestamp()),
            },
            TEST_JWT_SECRET,
            algorithm="HS256",
        )
        active_tenant = tenant or self.tenant
        return {
            "HTTP_AUTHORIZATION": f"Bearer {token}",
            "HTTP_X_TENANT_SLUG": active_tenant.slug,
        }

    def test_authorization_and_cross_canteen_isolation(self):
        # Staff denied
        resp_staff = self.client.get(
            f"/api/v1/canteens/{self.canteen.id}/items",
            **self._auth_headers(self.staff_user),
        )
        self.assertEqual(resp_staff.status_code, status.HTTP_403_FORBIDDEN)

        # must_change_password=True denied
        resp_locked = self.client.get(
            f"/api/v1/canteens/{self.canteen.id}/items",
            **self._auth_headers(self.must_change_admin),
        )
        self.assertEqual(resp_locked.status_code, status.HTTP_403_FORBIDDEN)

        # Cross-canteen denied
        resp_other_canteen = self.client.get(
            f"/api/v1/canteens/{self.other_canteen.id}/items",
            **self._auth_headers(self.canteen_admin),
        )
        self.assertEqual(resp_other_canteen.status_code, status.HTTP_403_FORBIDDEN)

        # Cross-tenant denied
        resp_other_tenant = self.client.get(
            f"/api/v1/canteens/{self.canteen.id}/items",
            **self._auth_headers(self.canteen_admin, tenant=self.other_tenant),
        )
        self.assertEqual(resp_other_tenant.status_code, status.HTTP_403_FORBIDDEN)

    def test_menu_crud_and_inventory_ledger_auto_sync(self):
        headers = self._auth_headers(self.canteen_admin)

        # Create inventory product with stock 5
        prod_resp = self.client.post(
            f"/api/v1/canteens/{self.canteen.id}/inventory/products",
            {"name": "Coke Can", "unit": "can", "current_stock": "5.00"},
            format="json",
            **headers,
        )
        self.assertEqual(prod_resp.status_code, status.HTTP_201_CREATED)
        product_id = prod_resp.data["id"]

        # Create linked menu item
        item_resp = self.client.post(
            f"/api/v1/canteens/{self.canteen.id}/items",
            {
                "name": "Chilled Coke",
                "price": "40.00",
                "veg_non_veg": "VEG",
                "category": "Beverages",
                "prep_time_minutes": 2,
                "gst_rate_percent": "12.00",
                "hsn_code": "220210",
                "inv_product_id": product_id,
            },
            format="json",
            **headers,
        )
        self.assertEqual(item_resp.status_code, status.HTTP_201_CREATED)
        item_id = item_resp.data["id"]
        self.assertFalse(item_resp.data["is_sold_out"])

        # Wastage of 6 exceeds stock -> rejected (400 NEGATIVE_STOCK_NOT_ALLOWED)
        bad_mov = self.client.post(
            f"/api/v1/canteens/{self.canteen.id}/inventory/movements",
            {"product_id": product_id, "movement_type": "WASTAGE", "quantity_delta": "6.00"},
            format="json",
            **headers,
        )
        self.assertEqual(bad_mov.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(bad_mov.data["code"], "NEGATIVE_STOCK_NOT_ALLOWED")

        # Wastage of 5 drops stock to 0 -> auto-syncs menu_items.is_sold_out = True
        zero_mov = self.client.post(
            f"/api/v1/canteens/{self.canteen.id}/inventory/movements",
            {"product_id": product_id, "movement_type": "WASTAGE", "quantity_delta": "5.00", "reason": "Damaged"},
            format="json",
            **headers,
        )
        self.assertEqual(zero_mov.status_code, status.HTTP_201_CREATED)
        self.assertTrue(zero_mov.data["is_sold_out_synced"])
        self.assertTrue(PublicMenuItem.objects.get(id=item_id).is_sold_out)

        # Restock +10 -> auto-syncs is_sold_out = False
        restock_mov = self.client.post(
            f"/api/v1/canteens/{self.canteen.id}/inventory/movements",
            {"product_id": product_id, "movement_type": "STOCK_IN", "quantity_delta": "10.00"},
            format="json",
            **headers,
        )
        self.assertEqual(restock_mov.status_code, status.HTTP_201_CREATED)
        self.assertFalse(restock_mov.data["is_sold_out_synced"])
        self.assertFalse(PublicMenuItem.objects.get(id=item_id).is_sold_out)
        self.assertEqual(PublicInvTransaction.objects.filter(product_id=product_id).count(), 2)

        # Daily food closeout upsert
        daily_resp = self.client.post(
            f"/api/v1/canteens/{self.canteen.id}/inventory/daily-food",
            {"item_id": item_id, "record_date": "2026-12-02", "prepared_qty": 30, "leftover_qty": 4},
            format="json",
            **headers,
        )
        self.assertEqual(daily_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(PublicInvDailyFood.objects.filter(item_id=item_id).count(), 1)

    def test_schedule_and_tax_config(self):
        headers = self._auth_headers(self.canteen_admin)

        sched_resp = self.client.put(
            f"/api/v1/canteens/{self.canteen.id}/schedule",
            {
                "slot_mode": "FIXED",
                "slots": [
                    {"label": "Slot 1", "start_time": "12:00", "end_time": "13:00", "cutoff_time": "12:30", "max_capacity": 100}
                ],
            },
            format="json",
            **headers,
        )
        self.assertEqual(sched_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(sched_resp.data["timezone"], "Asia/Kolkata")

        bad_tax = self.client.put(
            f"/api/v1/canteens/{self.canteen.id}/tax-config",
            {"gst_rate_percent": "35.00"},
            format="json",
            **headers,
        )
        self.assertEqual(bad_tax.status_code, status.HTTP_400_BAD_REQUEST)

        ok_tax = self.client.put(
            f"/api/v1/canteens/{self.canteen.id}/tax-config",
            {"gst_rate_percent": "5.00", "is_tax_inclusive": True},
            format="json",
            **headers,
        )
        self.assertEqual(ok_tax.status_code, status.HTTP_200_OK)

    @patch("infrastructure.supabase.client.SupabaseAdminClient.create_user")
    def test_provision_staff_and_list(self, mock_create_user):
        new_staff_id = uuid.uuid4()
        mock_create_user.return_value = new_staff_id
        headers = self._auth_headers(self.canteen_admin)

        resp = self.client.post(
            "/api/v1/accounts/provision-staff",
            {"name": "Counter Staff", "email": "counter@alpha.edu", "password": "TempPass123!"},
            format="json",
            **headers,
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(resp.data["role"], "STAFF")
        self.assertTrue(resp.data["must_change_password"])
        self.assertTrue(
            PublicAdminProvisioningAuditLog.objects.filter(
                target_user_id=new_staff_id, action="STAFF_PROVISIONED"
            ).exists()
        )

        list_resp = self.client.get("/api/v1/accounts/staff", **headers)
        self.assertEqual(list_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(list_resp.data["staff"]), 2)

    def test_review_single_reply_invariant(self):
        headers = self._auth_headers(self.canteen_admin)
        review = PublicReview.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            order_id=uuid.uuid4(),
            reviewer_id=self.student.id,
            rating=5,
            comment="Tasty food!",
        )

        resp1 = self.client.post(
            f"/api/v1/reviews/{review.id}/reply",
            {"admin_reply": "Thank you for your feedback!"},
            format="json",
            **headers,
        )
        self.assertEqual(resp1.status_code, status.HTTP_200_OK)
        self.assertIsNotNone(resp1.data["admin_reply"])

        resp2 = self.client.post(
            f"/api/v1/reviews/{review.id}/reply",
            {"admin_reply": "Second reply"},
            format="json",
            **headers,
        )
        self.assertEqual(resp2.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(resp2.data["code"], "ALREADY_ANSWERED")

    def test_no_show_strike_and_7_day_suspension(self):
        headers = self._auth_headers(self.canteen_admin)
        now = datetime.now(dt_timezone.utc)

        too_early_order = PublicCanteenOrder.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            user_id=self.student.id,
            status="READY",
            target_ready_by_time=now - timedelta(minutes=5),
            created_at=now - timedelta(minutes=20),
        )
        early_resp = self.client.post(
            f"/api/v1/orders/{too_early_order.id}/no-show",
            {},
            format="json",
            **headers,
        )
        self.assertEqual(early_resp.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(early_resp.data["code"], "NO_SHOW_GRACE_PERIOD_ACTIVE")

        eligible_order = PublicCanteenOrder.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            user_id=self.student.id,
            status="READY",
            target_ready_by_time=now - timedelta(minutes=20),
            created_at=now - timedelta(minutes=40),
        )
        ok_resp = self.client.post(
            f"/api/v1/orders/{eligible_order.id}/no-show",
            {"reason": "Uncollected"},
            format="json",
            **headers,
        )
        self.assertEqual(ok_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(ok_resp.data["status"], "NO_SHOW")
        self.assertEqual(ok_resp.data["strike_count"], 3)
        self.assertIsNotNone(ok_resp.data["suspended_until"])

        self.assertTrue(
            PublicStrikeAudit.objects.filter(order_id=eligible_order.id, action="NO_SHOW_STRIKE").exists()
        )
        self.assertTrue(
            PublicUserNotification.objects.filter(order_id=eligible_order.id, notification_type="NO_SHOW_STRIKE").exists()
        )

    def test_all_remaining_get_patch_delete_endpoints(self):
        headers = self._auth_headers(self.canteen_admin)

        # GET schedule & tax-config defaults before PUT
        sched_get = self.client.get(f"/api/v1/canteens/{self.canteen.id}/schedule", **headers)
        self.assertEqual(sched_get.status_code, status.HTTP_200_OK)
        self.assertEqual(sched_get.data["timezone"], "Asia/Kolkata")

        tax_get = self.client.get(f"/api/v1/canteens/{self.canteen.id}/tax-config", **headers)
        self.assertEqual(tax_get.status_code, status.HTTP_200_OK)
        self.assertEqual(tax_get.data["gst_rate_percent"], "5.00")

        # Create, GET, PATCH, DELETE menu item
        create_resp = self.client.post(
            f"/api/v1/canteens/{self.canteen.id}/items",
            {
                "name": "Masala Dosa",
                "price": "60.00",
                "veg_non_veg": "VEG",
                "category": "South Indian",
                "prep_time_minutes": 8,
            },
            format="json",
            **headers,
        )
        self.assertEqual(create_resp.status_code, status.HTTP_201_CREATED)
        item_id = create_resp.data["id"]

        list_items = self.client.get(f"/api/v1/canteens/{self.canteen.id}/items", **headers)
        self.assertEqual(list_items.status_code, status.HTTP_200_OK)
        self.assertEqual(len(list_items.data["items"]), 1)

        patch_resp = self.client.patch(
            f"/api/v1/canteens/{self.canteen.id}/items/{item_id}",
            {"price": "65.00", "is_sold_out": True},
            format="json",
            **headers,
        )
        self.assertEqual(patch_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(patch_resp.data["price"], "65.00")
        self.assertTrue(patch_resp.data["is_sold_out"])

        del_resp = self.client.delete(
            f"/api/v1/canteens/{self.canteen.id}/items/{item_id}",
            **headers,
        )
        self.assertEqual(del_resp.status_code, status.HTTP_204_NO_CONTENT)

        del_missing = self.client.delete(
            f"/api/v1/canteens/{self.canteen.id}/items/{item_id}",
            **headers,
        )
        self.assertEqual(del_missing.status_code, status.HTTP_404_NOT_FOUND)

        # GET inventory products & ledger
        prod_resp = self.client.post(
            f"/api/v1/canteens/{self.canteen.id}/inventory/products",
            {"name": "Tea Powder", "unit": "kg", "current_stock": "2.00"},
            format="json",
            **headers,
        )
        self.assertEqual(prod_resp.status_code, status.HTTP_201_CREATED)
        prod_id = prod_resp.data["id"]

        self.client.post(
            f"/api/v1/canteens/{self.canteen.id}/inventory/movements",
            {"product_id": prod_id, "movement_type": "STOCK_IN", "quantity_delta": "3.00"},
            format="json",
            **headers,
        )

        prods_get = self.client.get(f"/api/v1/canteens/{self.canteen.id}/inventory/products", **headers)
        self.assertEqual(prods_get.status_code, status.HTTP_200_OK)
        self.assertEqual(len(prods_get.data["products"]), 1)

        ledger_get = self.client.get(
            f"/api/v1/canteens/{self.canteen.id}/inventory/ledger?product_id={prod_id}",
            **headers,
        )
        self.assertEqual(ledger_get.status_code, status.HTTP_200_OK)
        self.assertEqual(len(ledger_get.data["transactions"]), 1)

        # GET reviews
        PublicReview.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            order_id=uuid.uuid4(),
            reviewer_id=self.student.id,
            rating=4,
            comment="Good!",
        )
        reviews_get = self.client.get("/api/v1/reviews/", **headers)
        self.assertEqual(reviews_get.status_code, status.HTTP_200_OK)
        self.assertEqual(len(reviews_get.data["reviews"]), 1)

        # Non-READY order cannot be marked NO_SHOW
        now = datetime.now(dt_timezone.utc)
        placed_order = PublicCanteenOrder.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            user_id=self.student.id,
            status="PLACED",
            target_ready_by_time=now - timedelta(minutes=30),
            created_at=now - timedelta(minutes=40),
        )
        bad_no_show = self.client.post(
            f"/api/v1/orders/{placed_order.id}/no-show",
            {},
            format="json",
            **headers,
        )
        self.assertEqual(bad_no_show.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(bad_no_show.data["code"], "INVALID_ORDER_STATE")
