"""Unit and API integration tests for PRD 1B Reorder, Request OTP, and Reviews."""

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

from domain.common.exceptions import ValidationDomainException
from domain.reviews.review_rules import (
    ReviewAlreadyAnsweredException,
    validate_admin_reply,
    validate_review_entry,
)
from infrastructure.persistence.models import (
    PublicCanteen,
    PublicCanteenTaxConfig,
    PublicConsumerMenuItem,
    PublicConsumerOrder,
    PublicLunchSlotConfig,
    PublicOrderItem,
    PublicOrderOtpChallenge,
    PublicOrderSecurityAuditLog,
    PublicProfile,
    PublicTenant,
    PublicUserFavorite,
)

TEST_JWT_SECRET = "test-only-hs256-secret-32-bytes-minimum!"
TEST_OTP_SECRET = "test-only-otp-hmac-secret-32-bytes!"


def _make_jwt(user_id) -> str:
    now = datetime.now(tz=UTC)
    payload = {
        "sub": str(user_id),
        "email": "user@skiptray.com",
        "aud": "authenticated",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=30)).timestamp()),
    }
    return jwt.encode(payload, TEST_JWT_SECRET, algorithm="HS256")


class ReviewDomainRulesTests(unittest.TestCase):
    def test_review_validation_and_single_reply_invariant(self) -> None:
        item_id = uuid4()
        ok = validate_review_entry(
            menu_item_id=item_id, rating=5, feedback_text="  Great dosa! "
        )
        self.assertEqual(ok.rating, 5)
        self.assertEqual(ok.feedback_text, "Great dosa!")

        with self.assertRaises(ValidationDomainException):
            validate_review_entry(menu_item_id=item_id, rating=6, feedback_text="ok")

        with self.assertRaises(ValidationDomainException):
            validate_review_entry(
                menu_item_id=item_id, rating=4, feedback_text="a" * 1001
            )

        with self.assertRaises(ReviewAlreadyAnsweredException):
            validate_admin_reply(existing_reply="Thanks!", reply_text="Twice")


@override_settings(
    SUPABASE_JWT_SECRET=TEST_JWT_SECRET,
    SUPABASE_URL="",
    OTP_HMAC_SECRET=TEST_OTP_SECRET,
)
class EngagementAPITests(APITestCase):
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
            f"CREATE TABLE IF NOT EXISTS menu_items (id {uuid_t} PRIMARY KEY, tenant_id {uuid_t} NOT NULL, canteen_id {uuid_t} NOT NULL, name TEXT NOT NULL, veg_non_veg TEXT NOT NULL, is_sold_out BOOLEAN NOT NULL DEFAULT FALSE, price NUMERIC NOT NULL DEFAULT 0, prep_time_minutes INTEGER DEFAULT 10, category TEXT DEFAULT 'Meals', gst_rate_percent NUMERIC NULL, hsn_code TEXT DEFAULT '996331', is_special BOOLEAN NOT NULL DEFAULT FALSE, special_tag TEXT NULL, special_expires_at {dt_t} NULL, inv_product_id {uuid_t} NULL, created_at {dt_t} NOT NULL, updated_at {dt_t} NOT NULL)",
            f"CREATE TABLE IF NOT EXISTS canteen_tax_configs (id {uuid_t} PRIMARY KEY, tenant_id {uuid_t} NOT NULL, canteen_id {uuid_t} NOT NULL UNIQUE, gst_rate_percent NUMERIC NOT NULL DEFAULT 5.00, is_tax_inclusive BOOLEAN NOT NULL DEFAULT TRUE, gstin TEXT NULL, updated_at {dt_t} NOT NULL)",
            f"CREATE TABLE IF NOT EXISTS lunch_slot_configs (id {uuid_t} PRIMARY KEY, canteen_id {uuid_t} UNIQUE, tenant_id {uuid_t}, service_start_time TEXT NOT NULL, service_end_time TEXT NOT NULL, slot_duration_minutes INTEGER NOT NULL, min_notice_minutes INTEGER NOT NULL, is_lunch_enabled BOOLEAN NOT NULL, is_sunday_closed BOOLEAN NOT NULL, disabled_slots {json_t} NOT NULL DEFAULT {json_arr}, slot_capacities {json_t} NOT NULL DEFAULT {json_obj}, custom_slots {json_t} NOT NULL DEFAULT {json_arr}, default_prep_time_minutes INTEGER, max_concurrent_orders INTEGER, order_cutoff_minutes INTEGER, slot_mode TEXT NOT NULL, created_at {dt_t} NOT NULL, updated_at {dt_t} NOT NULL)",
            f"CREATE TABLE IF NOT EXISTS canteen_daily_sequences (canteen_id {uuid_t} NOT NULL, seq_date DATE NOT NULL, last_value INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (canteen_id, seq_date))",
            f"CREATE TABLE IF NOT EXISTS user_favorites (id {uuid_t} PRIMARY KEY, tenant_id {uuid_t} NOT NULL, user_id {uuid_t} NOT NULL, canteen_id {uuid_t} NOT NULL, favorite_type TEXT NOT NULL, menu_item_id {uuid_t} NULL, preset_name TEXT NULL, preset_items {json_t} NULL, created_at {dt_t} NOT NULL)",
            f"CREATE TABLE IF NOT EXISTS orders (id {uuid_t} PRIMARY KEY, tenant_id {uuid_t} NOT NULL, canteen_id {uuid_t} NOT NULL, user_id {uuid_t} NOT NULL, payment_id {uuid_t} NULL, status TEXT NOT NULL, order_number INTEGER NOT NULL, pickup_time TEXT NOT NULL, requested_pickup_time {dt_t} NULL, estimated_prep_duration_minutes INTEGER NULL, planned_prep_start_time {dt_t} NULL, target_ready_by_time {dt_t} NULL, preparation_started_at {dt_t} NULL, accepted_at {dt_t} NULL, ready_at {dt_t} NULL, collected_at {dt_t} NULL, otp_used_at {dt_t} NULL, idempotency_key {uuid_t} UNIQUE NULL, is_takeaway BOOLEAN NULL, is_test BOOLEAN NULL, total_tax_amount NUMERIC NULL, cancellation_reason TEXT NULL, created_at {dt_t} NOT NULL)",
            f"CREATE TABLE IF NOT EXISTS order_items (id {uuid_t} PRIMARY KEY, order_id {uuid_t} NOT NULL, menu_item_id {uuid_t} NOT NULL, quantity INTEGER NOT NULL, unit_price NUMERIC NULL)",
            f"CREATE TABLE IF NOT EXISTS order_otp_challenges (id {uuid_t} PRIMARY KEY, order_id {uuid_t} NOT NULL, user_id {uuid_t} NOT NULL, tenant_id {uuid_t} NOT NULL, canteen_id {uuid_t} NOT NULL, otp_hash TEXT NULL, created_at {dt_t} NOT NULL, expires_at {dt_t} NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, max_attempts INTEGER NOT NULL DEFAULT 5, resend_available_at {dt_t} NOT NULL, status TEXT NOT NULL DEFAULT 'ACTIVE', verified_at {dt_t} NULL, verified_by {uuid_t} NULL)",
            f"CREATE TABLE IF NOT EXISTS order_security_audit_log (id {uuid_t} PRIMARY KEY, tenant_id {uuid_t} NOT NULL, canteen_id {uuid_t} NOT NULL, order_id {uuid_t} NOT NULL, actor_id {uuid_t} NOT NULL, action_type TEXT NOT NULL, attempt_count INTEGER NOT NULL DEFAULT 0, ip_address {inet_t} NULL, metadata {json_t} NOT NULL DEFAULT {json_obj}, created_at {dt_t} NOT NULL)",
            f"CREATE TABLE IF NOT EXISTS user_notifications (id TEXT PRIMARY KEY, user_id {uuid_t} NOT NULL, order_id {uuid_t} NULL, order_number INTEGER NULL, status TEXT NOT NULL, title TEXT NOT NULL, message TEXT NOT NULL, read BOOLEAN NOT NULL DEFAULT FALSE, created_at {dt_t} NOT NULL)",
            f"CREATE TABLE IF NOT EXISTS item_reviews (id {uuid_t} PRIMARY KEY, tenant_id {uuid_t} NOT NULL, order_id {uuid_t} NOT NULL, menu_item_id {uuid_t} NOT NULL, user_id {uuid_t} NOT NULL, rating INTEGER NOT NULL, feedback_text TEXT NULL, admin_reply TEXT NULL, created_at {dt_t} NOT NULL)",
        ]
        with connection.cursor() as cursor:
            for ddl in ddls:
                cursor.execute(ddl)

    @classmethod
    def tearDownClass(cls):
        with connection.cursor() as cursor:
            for tbl in (
                "item_reviews",
                "user_notifications",
                "order_security_audit_log",
                "order_otp_challenges",
                "order_items",
                "orders",
                "user_favorites",
                "canteen_daily_sequences",
                "lunch_slot_configs",
                "canteen_tax_configs",
                "menu_items",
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
            must_change_password=False,
        )
        self.staff = PublicProfile.objects.create(
            id=uuid4(),
            name="Counter Staff",
            role="STAFF",
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            must_change_password=False,
        )
        self.item_active = PublicConsumerMenuItem.objects.create(
            id=uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            name="Masala Dosa",
            veg_non_veg="VEG",
            price=Decimal("70.00"),
            prep_time_minutes=10,
            is_sold_out=False,
        )
        self.item_sold_out = PublicConsumerMenuItem.objects.create(
            id=uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            name="Vada",
            veg_non_veg="VEG",
            price=Decimal("30.00"),
            prep_time_minutes=8,
            is_sold_out=True,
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
            service_start_time="00:00",
            service_end_time="23:55",
            slot_duration_minutes=15,
            min_notice_minutes=5,
            is_lunch_enabled=True,
            is_sunday_closed=False,
            disabled_slots=[],
            slot_capacities={},
            custom_slots=[],
            default_prep_time_minutes=8,
            max_concurrent_orders=10,
            order_cutoff_minutes=0,
            slot_mode="FIXED",
        )
        self.collected_order = PublicConsumerOrder.objects.create(
            id=uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            user_id=self.student.id,
            status="COLLECTED",
            order_number=10,
            pickup_time="12:00",
        )
        PublicOrderItem.objects.create(
            id=uuid4(),
            order_id=self.collected_order.id,
            menu_item_id=self.item_active.id,
            quantity=1,
            unit_price=Decimal("60.00"),  # price changed from 60 -> 70
        )
        PublicOrderItem.objects.create(
            id=uuid4(),
            order_id=self.collected_order.id,
            menu_item_id=self.item_sold_out.id,
            quantity=2,
            unit_price=Decimal("30.00"),
        )

    def _auth(self, user_id) -> dict[str, str]:
        return {"HTTP_AUTHORIZATION": f"Bearer {_make_jwt(user_id)}"}

    def test_reorder_preview_and_execute_from_preset(self) -> None:
        preview = self.client.post(
            "/api/v1/orders/reorder/preview",
            {"source_type": "ORDER", "source_id": str(self.collected_order.id)},
            format="json",
            **self._auth(self.student.id),
        )
        self.assertEqual(preview.status_code, status.HTTP_200_OK)
        body = preview.json()
        self.assertTrue(body["has_price_changes"])
        self.assertTrue(body["has_sold_out_items"])
        self.assertEqual(len(body["items"]), 2)

        # Create preset & execute reorder excluding sold-out item (with explicit pickup_time if near midnight)
        preset = PublicUserFavorite.objects.create(
            id=uuid4(),
            tenant_id=self.tenant.id,
            user_id=self.student.id,
            canteen_id=self.canteen.id,
            favorite_type="PRESET",
            preset_name="Morning Combo",
            preset_items=[
                {"menu_item_id": str(self.item_active.id), "quantity": 1},
                {"menu_item_id": str(self.item_sold_out.id), "quantity": 1},
            ],
        )
        if body["next_feasible_slot"] is not None:
            re_res = self.client.post(
                "/api/v1/orders/reorder",
                {
                    "source_type": "PRESET",
                    "source_id": str(preset.id),
                    "is_takeaway": False,
                    "exclude_item_ids": [str(self.item_sold_out.id)],
                    "idempotency_key": str(uuid4()),
                },
                format="json",
                **self._auth(self.student.id),
            )
            self.assertEqual(re_res.status_code, status.HTTP_201_CREATED)
            self.assertEqual(len(re_res.json()["items"]), 1)

    def test_request_otp_cooldown_and_end_to_end_verify_pickup(self) -> None:
        ready_order = PublicConsumerOrder.objects.create(
            id=uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            user_id=self.student.id,
            status="READY",
            order_number=11,
            pickup_time="12:30",
        )

        # Consumer requests OTP
        otp_res = self.client.post(
            f"/api/v1/orders/{ready_order.id}/request-otp",
            {},
            format="json",
            **self._auth(self.student.id),
        )
        self.assertEqual(otp_res.status_code, status.HTTP_200_OK)
        otp_data = otp_res.json()
        self.assertEqual(len(otp_data["otp_code"]), 6)
        self.assertTrue(
            PublicOrderSecurityAuditLog.objects.filter(
                order_id=ready_order.id, action_type="OTP_GENERATED"
            ).exists()
        )

        # Immediate resend blocked by 60s cooldown (429)
        cooldown_res = self.client.post(
            f"/api/v1/orders/{ready_order.id}/request-otp",
            {},
            format="json",
            **self._auth(self.student.id),
        )
        self.assertEqual(cooldown_res.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
        self.assertEqual(cooldown_res.json()["code"], "OTP_COOLDOWN")

        # Staff verifies that exact generated OTP via Dev 4 endpoint
        verify_res = self.client.post(
            "/api/v1/orders/verify-pickup",
            {"order_id": str(ready_order.id), "otp_code": otp_data["otp_code"]},
            format="json",
            **self._auth(self.staff.id),
        )
        self.assertEqual(verify_res.status_code, status.HTTP_200_OK)
        self.assertEqual(verify_res.json()["status"], "COLLECTED")
        ready_order.refresh_from_db()
        self.assertEqual(ready_order.status, "COLLECTED")
        self.assertIsNotNone(ready_order.otp_used_at)

        # Locked challenge prevents new OTP request (423)
        locked_order = PublicConsumerOrder.objects.create(
            id=uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            user_id=self.student.id,
            status="READY",
            order_number=12,
            pickup_time="12:30",
        )
        PublicOrderOtpChallenge.objects.create(
            id=uuid4(),
            order_id=locked_order.id,
            user_id=self.student.id,
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            otp_hash="salt$deadbeef",
            status="LOCKED",
            attempts=5,
            max_attempts=5,
            expires_at=datetime.now(tz=UTC) + timedelta(minutes=5),
            resend_available_at=datetime.now(tz=UTC) - timedelta(seconds=10),
        )
        locked_res = self.client.post(
            f"/api/v1/orders/{locked_order.id}/request-otp",
            {},
            format="json",
            **self._auth(self.student.id),
        )
        self.assertEqual(locked_res.status_code, 423)
        self.assertEqual(locked_res.json()["code"], "OTP_LOCKED")

    def test_submit_reviews_and_duplicate_guard(self) -> None:
        res = self.client.post(
            "/api/v1/reviews/",
            {
                "order_id": str(self.collected_order.id),
                "reviews": [
                    {
                        "menu_item_id": str(self.item_active.id),
                        "rating": 5,
                        "feedback_text": "Crispy and hot!",
                    }
                ],
            },
            format="json",
            **self._auth(self.student.id),
        )
        self.assertEqual(res.status_code, status.HTTP_201_CREATED)
        self.assertEqual(len(res.json()["results"]), 1)

        dup = self.client.post(
            "/api/v1/reviews/",
            {
                "order_id": str(self.collected_order.id),
                "reviews": [
                    {
                        "menu_item_id": str(self.item_active.id),
                        "rating": 4,
                    }
                ],
            },
            format="json",
            **self._auth(self.student.id),
        )
        self.assertEqual(dup.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(dup.json()["code"], "REVIEW_ALREADY_EXISTS")

        # Item not in order -> 400
        bad_item = self.client.post(
            "/api/v1/reviews/",
            {
                "order_id": str(self.collected_order.id),
                "reviews": [{"menu_item_id": str(uuid4()), "rating": 3}],
            },
            format="json",
            **self._auth(self.student.id),
        )
        self.assertEqual(bad_item.status_code, status.HTTP_400_BAD_REQUEST)
