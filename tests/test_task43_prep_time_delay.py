"""Focused unit and API regression tests for base prep-time calculation without +1 min/item delay."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
import uuid

from django.db import connection
from django.test import SimpleTestCase, override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from domain.canteens.scheduling import (
    IST,
    LunchSlotConfigEntity,
    calculate_order_schedule,
    compute_prep_minutes,
)
from infrastructure.persistence.models import (
    PublicCanteen,
    PublicInvProduct,
    PublicLunchSlotConfig,
    PublicMenuItem,
    PublicProfile,
    PublicTenant,
    PublicTenantSettings,
)
from infrastructure.persistence.repositories import DjangoOrderRepository
from interface.v1.tests import TEST_JWT_SECRET, _build_ddl_statements, _make_supabase_jwt


class PrepTimeCalculationUnitTests(SimpleTestCase):
    """Unit tests verifying compute_prep_minutes uses base calculation with no +1 min/item delay."""

    def test_multiple_units_do_not_add_fixed_per_item_delay(self) -> None:
        for qty in (1, 2, 3, 4, 5):
            self.assertEqual(compute_prep_minutes([10], qty), 10)

    def test_quantity_and_multiple_lines_use_max_base_only(self) -> None:
        self.assertEqual(compute_prep_minutes([10], 3), 10)
        self.assertEqual(compute_prep_minutes([10, 6], 3), 10)
        self.assertEqual(compute_prep_minutes([10, 6], 4), 10)
        self.assertEqual(compute_prep_minutes([6, 14], 5), 14)
        self.assertEqual(compute_prep_minutes([], 5), 8)

    def test_recalculation_is_idempotent_respects_bounds_and_ready_lead_time(self) -> None:
        first = compute_prep_minutes([10, 8], 4)
        second = compute_prep_minutes([10, 8], 4)
        self.assertEqual(first, 10)
        self.assertEqual(second, 10)

        # Clamped to [8, 35] without item-count inflation
        self.assertEqual(compute_prep_minutes([4], 5), 8)
        self.assertEqual(compute_prep_minutes([30], 10), 30)
        self.assertEqual(compute_prep_minutes([40], 1), 35)

        # Scheduling lead-time uses corrected 10m duration even with 5 items (11m before slot suffices)
        cfg = LunchSlotConfigEntity(
            is_lunch_enabled=True,
            is_sunday_closed=False,
            service_start_time="12:00",
            service_end_time="13:00",
            slot_duration_minutes=30,
            default_slot_capacity=50,
            max_concurrent_orders=50,
            min_notice_minutes=0,
            order_cutoff_minutes=0,
        )
        now_ist = datetime(2027, 1, 15, 11, 49, tzinfo=IST)
        target_ready_utc, prep_minutes = calculate_order_schedule(
            config=cfg,
            requested_slot_label="12:00",
            target_date=now_ist.date(),
            now_ist=now_ist,
            item_prep_times=[10, 6],
            total_quantity=5,
            slot_order_counts={},
            concurrent_active_count=0,
        )
        self.assertEqual(prep_minutes, 10)
        self.assertEqual(target_ready_utc, datetime(2027, 1, 15, 12, 0, tzinfo=IST).astimezone(UTC))


@override_settings(
    SUPABASE_JWT_SECRET=TEST_JWT_SECRET,
    SUPABASE_URL="",
    SECURE_SSL_REDIRECT=False,
)
class PrepTimeOrderAndKitchenQueueAPITests(APITestCase):
    """API integration tests verifying consistent prep and ready times across order endpoints."""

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

    @classmethod
    def tearDownClass(cls) -> None:
        with connection.cursor() as cursor:
            if connection.vendor == "postgresql":
                cursor.execute("DROP TABLE IF EXISTS auth.users")
            for table in (
                "order_delay_logs",
                "order_security_audit_log",
                "admin_provisioning_audit_log",
                "strike_audit",
                "user_notifications",
                "user_devices",
                "user_favorites",
                "item_reviews",
                "order_otp_challenges",
                "order_items",
                "menu_items",
                "inv_daily_food",
                "inv_transactions",
                "inv_products",
                "canteen_daily_sequences",
                "canteen_tax_configs",
                "lunch_slot_configs",
                "orders",
                "canteens",
                "profiles",
                "tenant_settings",
                "tenants",
            ):
                cursor.execute(f"DROP TABLE IF EXISTS {table}")
        super().tearDownClass()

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

        slots_resp = self.client.get(
            f"/api/v1/canteens/{self.canteen.id}/slots/?prep_minutes=10",
            **self.student_headers,
        )
        self.assertEqual(slots_resp.status_code, status.HTTP_200_OK)
        self.slot_label = slots_resp.data["next_feasible_slot"]
        self.assertIsNotNone(self.slot_label)

    def test_order_creation_active_orders_and_kitchen_queue_consistent_without_per_item_delay(
        self,
    ) -> None:
        # 1. Single item (qty=1, base=10) -> 10 min; ignores client-supplied prep_time_minutes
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
        self.assertEqual(r1.status_code, status.HTTP_201_CREATED, msg=r1.data)
        self.assertEqual(r1.data["prep_time_minutes"], 10)

        # 2. Multi-item equivalent order (qty=2 + 1 = 3, max base=10) -> still 10 min (no +1/item)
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
        self.assertEqual(r2.status_code, status.HTTP_201_CREATED, msg=r2.data)
        self.assertEqual(r2.data["prep_time_minutes"], 10)
        self.assertEqual(r2.data["target_ready_by_time"], r1.data["target_ready_by_time"])

        # Idempotent replay returns identical prep_time_minutes and target_ready_by_time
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
        self.assertEqual(r2_replay.data["prep_time_minutes"], 10)
        self.assertEqual(r2_replay.data["target_ready_by_time"], r2.data["target_ready_by_time"])

        # Active orders endpoint matches persisted prep_time_minutes and target_ready_by_time
        active = self.client.get("/api/v1/orders/active/", **self.student_headers)
        self.assertEqual(active.status_code, status.HTTP_200_OK)
        active_by_id = {str(o["id"]): o for o in active.data["results"]}
        self.assertEqual(active_by_id[str(r1.data["id"])]["prep_time_minutes"], 10)
        self.assertEqual(active_by_id[str(r2.data["id"])]["prep_time_minutes"], 10)
        self.assertEqual(
            active_by_id[str(r1.data["id"])]["target_ready_by_time"],
            r1.data["target_ready_by_time"],
        )
        self.assertEqual(
            active_by_id[str(r2.data["id"])]["target_ready_by_time"],
            r2.data["target_ready_by_time"],
        )

        # Repository detail lookup matches the exact same persisted values
        order_repo = DjangoOrderRepository()
        detail_1 = order_repo.get_order_by_id(uuid.UUID(str(r1.data["id"])))
        detail_2 = order_repo.get_order_by_id(uuid.UUID(str(r2.data["id"])))
        self.assertIsNotNone(detail_1)
        self.assertIsNotNone(detail_2)
        assert detail_1 is not None and detail_2 is not None
        self.assertEqual(detail_1["prep_time_minutes"], 10)
        self.assertEqual(detail_2["prep_time_minutes"], 10)
        self.assertEqual(detail_1["target_ready_by_time"], r1.data["target_ready_by_time"])
        self.assertEqual(detail_2["target_ready_by_time"], r2.data["target_ready_by_time"])

        # Kitchen queue returns consistent prep_time_minutes and target_ready_by_time
        kq = self.client.get("/api/v1/orders/kitchen-queue/", **self.staff_headers)
        self.assertEqual(kq.status_code, status.HTTP_200_OK)
        kq_by_id = {str(o["id"]): o for o in kq.data["orders"]}
        self.assertEqual(kq_by_id[str(r1.data["id"])]["prep_time_minutes"], 10)
        self.assertEqual(kq_by_id[str(r2.data["id"])]["prep_time_minutes"], 10)
        self.assertEqual(
            kq_by_id[str(r1.data["id"])]["target_ready_by_time"],
            r1.data["target_ready_by_time"],
        )
        self.assertEqual(
            kq_by_id[str(r2.data["id"])]["target_ready_by_time"],
            r2.data["target_ready_by_time"],
        )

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
