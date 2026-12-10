"""Focused unit and API integration tests for Task 43 (+1 min prep delay per added item)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
import uuid

from django.db import connection
from django.test import SimpleTestCase, override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from domain.canteens.scheduling import compute_prep_minutes
from infrastructure.persistence.models import (
    PublicCanteen,
    PublicInvProduct,
    PublicLunchSlotConfig,
    PublicMenuItem,
    PublicProfile,
    PublicTenant,
    PublicTenantSettings,
)
from interface.v1.tests import TEST_JWT_SECRET, _build_ddl_statements, _make_supabase_jwt


class PrepTimeCalculationUnitTests(SimpleTestCase):
    """Unit tests for compute_prep_minutes (+1 min per additional unit)."""

    def test_basic_one_two_three_four_five_items_from_10_min_base(self) -> None:
        self.assertEqual(compute_prep_minutes([10], 1), 10)
        self.assertEqual(compute_prep_minutes([10], 2), 11)
        self.assertEqual(compute_prep_minutes([10], 3), 12)
        self.assertEqual(compute_prep_minutes([10], 4), 13)
        self.assertEqual(compute_prep_minutes([10], 5), 14)

    def test_quantity_and_multiple_lines_use_total_units_and_max_base(self) -> None:
        # 1 line with 3 units == 2 lines with 2+1 units when max base is 10
        self.assertEqual(compute_prep_minutes([10], 3), 12)
        self.assertEqual(compute_prep_minutes([10, 6], 3), 12)
        # Adding/removing units recalculates deterministically
        self.assertEqual(compute_prep_minutes([10, 6], 4), 13)
        self.assertEqual(compute_prep_minutes([10], 1), 10)

    def test_recalculation_is_idempotent_and_respects_bounds(self) -> None:
        first = compute_prep_minutes([10, 8], 4)
        second = compute_prep_minutes([10, 8], 4)
        self.assertEqual(first, 13)
        self.assertEqual(second, 13)
        # Additional delay capped at +10 min and total clamped to [8, 35]
        self.assertEqual(compute_prep_minutes([4], 1), 8)
        self.assertEqual(compute_prep_minutes([10], 20), 20)
        self.assertEqual(compute_prep_minutes([30], 10), 35)


@override_settings(
    SUPABASE_JWT_SECRET=TEST_JWT_SECRET,
    SUPABASE_URL="",
    SECURE_SSL_REDIRECT=False,
)
class PrepTimeOrderAndKitchenQueueAPITests(APITestCase):
    """API integration tests verifying backend prep-time calculation in orders & kitchen queue."""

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

    def setUp(self) -> None:
        super().setUp()
        with connection.cursor() as cursor:
            for tbl in (
                "order_items",
                "orders",
                "menu_items",
                "inv_products",
                "lunch_slot_configs",
                "canteens",
                "profiles",
                "tenant_settings",
                "tenants",
            ):
                cursor.execute(f"DELETE FROM {tbl}")

        self.tenant = PublicTenant.objects.create(
            id=uuid.uuid4(),
            name="Task43 Uni",
            slug="task43-uni",
            is_active=True,
        )
        PublicTenantSettings.objects.create(
            id=uuid.uuid4(),
            tenant=self.tenant,
            display_name="Task43 Uni",
        )
        self.canteen = PublicCanteen.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            name="Main Canteen",
            is_active=True,
        )
        PublicLunchSlotConfig.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            is_lunch_enabled=True,
            is_sunday_closed=False,
            service_start_time="00:00",
            service_end_time="23:59",
            slot_duration_minutes=30,
            default_slot_capacity=50,
            max_concurrent_orders=50,
            min_notice_minutes=0,
            order_cutoff_minutes=0,
            kitchen_parallelism=2,
        )
        self.product_a = PublicInvProduct.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            product_name="Dosa Batter",
            current_stock=50,
        )
        self.item_10m = PublicMenuItem.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            name="Masala Dosa",
            price=Decimal("60.00"),
            prep_time_minutes=10,
            inv_product_id=self.product_a.id,
        )
        self.item_6m = PublicMenuItem.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            name="Filter Coffee",
            price=Decimal("25.00"),
            prep_time_minutes=6,
        )

        self.student_id = uuid.uuid4()
        self.staff_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=self.student_id,
            name="Student One",
            role="STUDENT",
            tenant_id=self.tenant.id,
        )
        PublicProfile.objects.create(
            id=self.staff_id,
            name="Staff One",
            role="STAFF",
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
        )
        self.student_headers = {
            "HTTP_AUTHORIZATION": f"Bearer {_make_supabase_jwt(self.student_id, 's1@uni.edu')}",
            "HTTP_X_TENANT_SLUG": self.tenant.slug,
        }
        self.staff_headers = {
            "HTTP_AUTHORIZATION": f"Bearer {_make_supabase_jwt(self.staff_id, 'staff@uni.edu')}",
            "HTTP_X_TENANT_SLUG": self.tenant.slug,
        }

        now_local = datetime.now(UTC).astimezone()
        next_hour = (now_local + timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
        self.slot_label = next_hour.strftime("%H:%M")

    def test_order_creation_calculates_plus_one_min_per_added_item_and_reflects_in_kitchen_queue(
        self,
    ) -> None:
        # 1. Single item (qty=1, base=10) -> 10 min; ignores frontend-supplied prep_time_minutes
        r1 = self.client.post(
            "/api/v1/orders/",
            {
                "canteen_id": str(self.canteen.id),
                "pickup_time": self.slot_label,
                "is_takeaway": False,
                "idempotency_key": str(uuid.uuid4()),
                "prep_time_minutes": 99,
                "items": [{"menu_item_id": str(self.item_10m.id), "quantity": 1}],
            },
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r1.status_code, status.HTTP_201_CREATED)
        self.assertEqual(r1.data["prep_time_minutes"], 10)

        # 2. Multiple items across lines (qty=2 + 1 = 3, max base=10) -> 10 + 2 = 12 min
        idem_key_2 = str(uuid.uuid4())
        r2 = self.client.post(
            "/api/v1/orders/",
            {
                "canteen_id": str(self.canteen.id),
                "pickup_time": self.slot_label,
                "is_takeaway": False,
                "idempotency_key": idem_key_2,
                "items": [
                    {"menu_item_id": str(self.item_10m.id), "quantity": 2},
                    {"menu_item_id": str(self.item_6m.id), "quantity": 1},
                ],
            },
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r2.status_code, status.HTTP_201_CREATED)
        self.assertEqual(r2.data["prep_time_minutes"], 12)

        # Idempotent replay does not accumulate duplicate delay
        r2_replay = self.client.post(
            "/api/v1/orders/",
            {
                "canteen_id": str(self.canteen.id),
                "pickup_time": self.slot_label,
                "is_takeaway": False,
                "idempotency_key": idem_key_2,
                "items": [
                    {"menu_item_id": str(self.item_10m.id), "quantity": 2},
                    {"menu_item_id": str(self.item_6m.id), "quantity": 1},
                ],
            },
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r2_replay.data["prep_time_minutes"], 12)

        # Kitchen queue exposes exact prep_time_minutes per order without cross-order contamination
        kq = self.client.get("/api/v1/orders/kitchen-queue/", **self.staff_headers)
        self.assertEqual(kq.status_code, status.HTTP_200_OK)
        by_id = {str(o["id"]): o for o in kq.data["orders"]}
        self.assertEqual(by_id[str(r1.data["id"])]["prep_time_minutes"], 10)
        self.assertEqual(by_id[str(r2.data["id"])]["prep_time_minutes"], 12)

        # Invalid quantity rejected with 400
        bad_qty = self.client.post(
            "/api/v1/orders/",
            {
                "canteen_id": str(self.canteen.id),
                "pickup_time": self.slot_label,
                "is_takeaway": False,
                "idempotency_key": str(uuid.uuid4()),
                "items": [{"menu_item_id": str(self.item_10m.id), "quantity": 0}],
            },
            format="json",
            **self.student_headers,
        )
        self.assertEqual(bad_qty.status_code, status.HTTP_400_BAD_REQUEST)
