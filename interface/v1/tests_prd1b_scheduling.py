"""Unit and API integration tests for PRD 1B Smart Prep Scheduling & Live Queue Engine."""

from __future__ import annotations

import unittest
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import jwt
from django.db import connection
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from domain.canteens.scheduling import (
    IST_TZ,
    ActiveQueueOrder,
    LunchSlotConfigData,
    ServiceClosedException,
    SlotValidationException,
    SundayClosedException,
    calculate_live_queue_status,
    compute_prep_minutes,
    evaluate_slots_for_date,
    validate_requested_slot,
)
from infrastructure.persistence.models import (
    PublicCanteen,
    PublicConsumerOrder,
    PublicLunchSlotConfig,
    PublicProfile,
    PublicTenant,
)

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


class SchedulingDomainTests(unittest.TestCase):
    def test_prep_minutes_formula_clamped(self) -> None:
        self.assertEqual(compute_prep_minutes([5], 1), 8)
        self.assertEqual(compute_prep_minutes([12, 8], 4), 15)
        self.assertEqual(compute_prep_minutes([30], 20), 35)

    def test_validation_order_and_next_feasible_slot(self) -> None:
        # Wednesday Dec 2, 2026 at 11:30 IST
        now_ist = datetime(2026, 12, 2, 11, 30, tzinfo=IST_TZ)
        now_utc = now_ist.astimezone(UTC)
        target_date = date(2026, 12, 2)

        cfg = LunchSlotConfigData(
            service_start_time="11:15",
            service_end_time="13:00",
            slot_duration_minutes=15,
            min_notice_minutes=20,
            order_cutoff_minutes=10,
            disabled_slots=("12:15",),
            slot_capacities={"12:00": 2},
            max_concurrent_orders=10,
        )

        # Disabled lunch -> ServiceClosedException
        with self.assertRaises(ServiceClosedException):
            evaluate_slots_for_date(
                LunchSlotConfigData(is_lunch_enabled=False),
                target_date=target_date,
                now_utc=now_utc,
                prep_minutes=12,
            )

        # Sunday closed -> SundayClosedException (Dec 6, 2026 is Sunday)
        with self.assertRaises(SundayClosedException):
            evaluate_slots_for_date(
                cfg,
                target_date=date(2026, 12, 6),
                now_utc=now_utc,
                prep_minutes=12,
            )

        # 12:00 at capacity (2/2), 12:15 disabled -> next feasible is 12:30
        with self.assertRaises(SlotValidationException) as cap_ctx:
            validate_requested_slot(
                cfg,
                target_date=target_date,
                slot_label="12:00",
                now_utc=now_utc,
                prep_minutes=12,
                slot_order_counts={"12:00": 2},
            )
        self.assertEqual(cap_ctx.exception.code, "CAPACITY_EXCEEDED")
        self.assertEqual(cap_ctx.exception.extra["next_feasible_slot"], "12:30")

        # Valid 12:30 slot succeeds with IST prep timings
        ok = validate_requested_slot(
            cfg,
            target_date=target_date,
            slot_label="12:30",
            now_utc=now_utc,
            prep_minutes=12,
            slot_order_counts={"12:00": 2},
        )
        self.assertEqual(ok.slot_label, "12:30")
        self.assertEqual(
            ok.target_ready_by_time, datetime(2026, 12, 2, 12, 30, tzinfo=IST_TZ)
        )
        self.assertEqual(
            ok.planned_prep_start_time, datetime(2026, 12, 2, 12, 18, tzinfo=IST_TZ)
        )

    def test_live_queue_wait_and_delay_math(self) -> None:
        now_ist = datetime(2026, 12, 2, 12, 20, tzinfo=IST_TZ)
        now_utc = now_ist.astimezone(UTC)

        orders = [
            ActiveQueueOrder(
                status="PREPARING",
                estimated_prep_duration_minutes=15,
                preparation_started_at=now_ist - timedelta(minutes=5),
                target_ready_by_time=now_ist - timedelta(minutes=7),
            ),
            ActiveQueueOrder(
                status="ACCEPTED",
                estimated_prep_duration_minutes=10,
                preparation_started_at=None,
                target_ready_by_time=now_ist + timedelta(minutes=5),
            ),
        ]
        res = calculate_live_queue_status(
            orders, now_utc=now_utc, kitchen_parallelism=3
        )
        # Remaining = (15-5) + 10 = 20 -> ceil(20/3) = 7; delay = 7 min
        self.assertEqual(res.active_orders, 2)
        self.assertEqual(res.estimated_wait_minutes, 7)
        self.assertEqual(res.delay_minutes, 7)


@override_settings(SUPABASE_JWT_SECRET=TEST_JWT_SECRET, SUPABASE_URL="")
class SchedulingAPITests(APITestCase):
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
            f"CREATE TABLE IF NOT EXISTS lunch_slot_configs (id {uuid_t} PRIMARY KEY, canteen_id {uuid_t} UNIQUE, tenant_id {uuid_t}, service_start_time TEXT NOT NULL, service_end_time TEXT NOT NULL, slot_duration_minutes INTEGER NOT NULL, min_notice_minutes INTEGER NOT NULL, is_lunch_enabled BOOLEAN NOT NULL, is_sunday_closed BOOLEAN NOT NULL, disabled_slots {json_t} NOT NULL DEFAULT {json_arr}, slot_capacities {json_t} NOT NULL DEFAULT {json_obj}, custom_slots {json_t} NOT NULL DEFAULT {json_arr}, default_prep_time_minutes INTEGER, max_concurrent_orders INTEGER, order_cutoff_minutes INTEGER, slot_mode TEXT NOT NULL, created_at {dt_t} NOT NULL, updated_at {dt_t} NOT NULL)",
            f"CREATE TABLE IF NOT EXISTS orders (id {uuid_t} PRIMARY KEY, tenant_id {uuid_t} NOT NULL, canteen_id {uuid_t} NOT NULL, user_id {uuid_t} NOT NULL, payment_id {uuid_t} NULL, status TEXT NOT NULL, order_number INTEGER NOT NULL, pickup_time TEXT NOT NULL, requested_pickup_time {dt_t} NULL, estimated_prep_duration_minutes INTEGER NULL, planned_prep_start_time {dt_t} NULL, target_ready_by_time {dt_t} NULL, preparation_started_at {dt_t} NULL, accepted_at {dt_t} NULL, ready_at {dt_t} NULL, collected_at {dt_t} NULL, otp_used_at {dt_t} NULL, idempotency_key {uuid_t} NULL, is_takeaway BOOLEAN NULL, is_test BOOLEAN NULL, total_tax_amount NUMERIC NULL, cancellation_reason TEXT NULL, created_at {dt_t} NOT NULL)",
        ]
        with connection.cursor() as cursor:
            for ddl in ddls:
                cursor.execute(ddl)

    @classmethod
    def tearDownClass(cls):
        with connection.cursor() as cursor:
            for tbl in (
                "orders",
                "lunch_slot_configs",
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
        self.other_tenant = PublicTenant.objects.create(
            id=uuid4(), name="Uni Two", slug="uni-two", is_active=True
        )
        self.canteen = PublicCanteen.objects.create(
            id=uuid4(), tenant_id=self.tenant.id, name="Central Mess", is_active=True
        )
        self.student = PublicProfile.objects.create(
            id=uuid4(),
            name="Asha",
            role="STUDENT",
            tenant_id=self.tenant.id,
            must_change_password=False,
        )
        self.staff = PublicProfile.objects.create(
            id=uuid4(),
            name="Staff",
            role="STAFF",
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            must_change_password=False,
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
            disabled_slots=["12:15"],
            slot_capacities={"12:00": 5},
            custom_slots=[],
            default_prep_time_minutes=10,
            max_concurrent_orders=10,
            order_cutoff_minutes=10,
            slot_mode="FIXED",
        )

    def _auth(self, user_id) -> dict[str, str]:
        return {"HTTP_AUTHORIZATION": f"Bearer {_make_jwt(user_id)}"}

    def test_slots_and_queue_status_endpoints(self) -> None:
        future_monday = date(2099, 1, 5)
        res = self.client.get(
            f"/api/v1/canteens/{self.canteen.id}/slots?prep_minutes=12&date={future_monday.isoformat()}",
            **self._auth(self.student.id),
        )
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        body = res.json()
        self.assertEqual(body["next_feasible_slot"], "12:00")
        self.assertEqual(len(body["slots"]), 4)
        self.assertFalse(body["slots"][1]["is_available"])
        self.assertEqual(body["slots"][1]["reason_code"], "SLOT_DISABLED")

        now_utc = datetime.now(tz=UTC)
        PublicConsumerOrder.objects.create(
            id=uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            user_id=self.student.id,
            status="ACCEPTED",
            order_number=1,
            pickup_time="12:00",
            estimated_prep_duration_minutes=12,
            target_ready_by_time=now_utc - timedelta(minutes=4),
        )
        q_res = self.client.get(
            f"/api/v1/canteens/{self.canteen.id}/queue-status",
            **self._auth(self.student.id),
        )
        self.assertEqual(q_res.status_code, status.HTTP_200_OK)
        q_body = q_res.json()
        self.assertEqual(q_body["active_orders"], 1)
        self.assertEqual(q_body["estimated_wait_minutes"], 4)
        self.assertGreaterEqual(q_body["delay_minutes"], 4)

        # Staff role blocked on consumer endpoint
        forbidden = self.client.get(
            f"/api/v1/canteens/{self.canteen.id}/queue-status",
            **self._auth(self.staff.id),
        )
        self.assertEqual(forbidden.status_code, status.HTTP_403_FORBIDDEN)
