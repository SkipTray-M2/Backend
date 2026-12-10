"""Unit and API integration tests for PRD 1B (Consumer) and PRD 3B (Canteen Admin)."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone as dt_timezone
from decimal import Decimal
from unittest.mock import patch
import uuid

from django.db import connection
from django.test import SimpleTestCase, override_settings
import jwt
from rest_framework import status
from rest_framework.test import APITestCase

from domain.accounts.policies import StrikePolicy
from domain.canteens.scheduling import (
    IST,
    LunchSlotConfigEntity,
    calculate_order_schedule,
    compute_live_queue_metrics,
    compute_prep_minutes,
    generate_slots,
)
from domain.common.exceptions import (
    OrderAlreadyAcceptedException,
    ServiceClosedException,
    SlotValidationException,
    SundayClosedException,
    UserSuspendedException,
)
from domain.orders.otp import (
    OTP_MAX_ATTEMPTS,
    create_otp_challenge,
    ensure_otp_request_allowed,
    verify_otp_hash,
)
from domain.orders.state_machine import ensure_consumer_can_cancel, ensure_no_show_eligible
from infrastructure.persistence.models import (
    PublicAdminProvisioningAuditLog,
    PublicCanteen,
    PublicCanteenTaxConfig,
    PublicInvDailyFood,
    PublicInvProduct,
    PublicInvTransaction,
    PublicItemReview,
    PublicLunchSlotConfig,
    PublicMenuItem,
    PublicOrder,
    PublicOrderItem,
    PublicOrderOtpChallenge,
    PublicOrderSecurityAuditLog,
    PublicProfile,
    PublicStrikeAudit,
    PublicTenant,
    PublicTenantSettings,
    PublicUserDevice,
    PublicUserFavorite,
    PublicUserNotification,
)
from interface.v1.tests import TEST_JWT_SECRET, _build_ddl_statements


def _make_jwt(user_id: uuid.UUID, email: str = "user@uni.edu") -> str:
    now = datetime.now(dt_timezone.utc)
    payload = {
        "sub": str(user_id),
        "email": email,
        "aud": "authenticated",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(hours=1)).timestamp()),
    }
    return jwt.encode(payload, TEST_JWT_SECRET, algorithm="HS256")


class _FakeAuthGateway:
    def __init__(self) -> None:
        self.created_users: list[dict] = []

    def create_user(self, *, email: str, password: str, name: str) -> uuid.UUID:
        uid = uuid.uuid4()
        self.created_users.append({"id": uid, "email": email, "name": name})
        return uid

    def delete_user(self, user_id: uuid.UUID) -> None:
        pass

    def revoke_sessions_for_users(self, user_ids: list[uuid.UUID]) -> None:
        pass


class _FakePushGateway:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    def send_push(self, *, tokens: list[str], title: str, body: str, data: dict | None = None) -> None:
        self.sent.append({"tokens": tokens, "title": title, "body": body, "data": data})


class DomainSchedulingAndOtpTests(SimpleTestCase):
    def test_prep_minutes_clamp_and_slot_generation(self) -> None:
        self.assertEqual(compute_prep_minutes([4], 1), 8)
        self.assertEqual(compute_prep_minutes([30], 10), 35)
        self.assertEqual(compute_prep_minutes([12], 4), 15)

        fixed_cfg = LunchSlotConfigEntity(
            slot_mode="FIXED",
            service_start_time="12:00",
            service_end_time="13:00",
            slot_duration_minutes=20,
        )
        self.assertEqual([s[0] for s in generate_slots(fixed_cfg)], ["12:00", "12:20", "12:40"])

        custom_cfg = LunchSlotConfigEntity(
            slot_mode="CUSTOM",
            service_start_time="11:30",
            service_end_time="15:00",
            custom_slots=("12:00-12:20", "12:30-12:50"),
        )
        self.assertEqual([s[0] for s in generate_slots(custom_cfg)], ["12:00-12:20", "12:30-12:50"])

    def test_schedule_validation_order_and_next_feasible_slot(self) -> None:
        thursday = date(2026, 12, 3)
        now_ist = datetime(2026, 12, 3, 11, 50, tzinfo=IST)

        with self.assertRaises(ServiceClosedException):
            calculate_order_schedule(
                config=LunchSlotConfigEntity(is_lunch_enabled=False),
                requested_slot_label="12:30",
                target_date=thursday,
                now_ist=now_ist,
                item_prep_times=[10],
                total_quantity=1,
                slot_order_counts={},
                concurrent_active_count=0,
            )

        sunday = date(2026, 12, 6)
        with self.assertRaises(SundayClosedException):
            calculate_order_schedule(
                config=LunchSlotConfigEntity(is_sunday_closed=True),
                requested_slot_label="12:30",
                target_date=sunday,
                now_ist=datetime(2026, 12, 6, 10, 0, tzinfo=IST),
                item_prep_times=[10],
                total_quantity=1,
                slot_order_counts={},
                concurrent_active_count=0,
            )

        cfg = LunchSlotConfigEntity(
            service_start_time="11:30",
            service_end_time="13:00",
            slot_duration_minutes=15,
            disabled_slots=("12:15",),
            slot_capacities={"12:30": 1},
            min_notice_minutes=10,
            order_cutoff_minutes=5,
        )
        with self.assertRaises(SlotValidationException) as ctx:
            calculate_order_schedule(
                config=cfg,
                requested_slot_label="12:30",
                target_date=thursday,
                now_ist=datetime(2026, 12, 3, 12, 18, tzinfo=IST),
                item_prep_times=[10],
                total_quantity=1,
                slot_order_counts={"12:30": 1},
                concurrent_active_count=1,
            )
        self.assertEqual(ctx.exception.code, "CAPACITY_EXCEEDED")
        self.assertEqual(ctx.exception.http_status, 409)
        self.assertEqual(ctx.exception.extra["next_feasible_slot"], "12:45")

    def test_live_queue_math_otp_and_state_machine(self) -> None:
        now_ist = datetime(2026, 12, 3, 12, 20, tzinfo=IST)
        metrics = compute_live_queue_metrics(
            active_orders=[
                {
                    "status": "PREPARING",
                    "prep_time_minutes": 15,
                    "accepted_at": now_ist - timedelta(minutes=5),
                    "target_ready_by_time": now_ist - timedelta(minutes=4),
                },
                {
                    "status": "ACCEPTED",
                    "prep_time_minutes": 10,
                    "accepted_at": now_ist - timedelta(minutes=2),
                    "target_ready_by_time": now_ist + timedelta(minutes=5),
                },
            ],
            kitchen_parallelism=2,
            now_ist=now_ist,
        )
        self.assertEqual(metrics["active_orders"], 2)
        self.assertEqual(metrics["estimated_wait_minutes"], 9)
        self.assertEqual(metrics["delay_minutes"], 4)

        order_id = uuid.uuid4()
        now_utc = datetime(2026, 12, 3, 6, 0, tzinfo=dt_timezone.utc)
        challenge = create_otp_challenge(secret_key="secret", order_id=order_id, now_utc=now_utc)
        self.assertEqual(len(challenge.otp_code), 6)
        self.assertTrue(
            verify_otp_hash(
                secret_key="secret",
                order_id=order_id,
                otp_code=challenge.otp_code,
                stored_hash=challenge.otp_hash,
            )
        )
        self.assertFalse(
            verify_otp_hash(
                secret_key="secret",
                order_id=order_id,
                otp_code="999999",
                stored_hash=challenge.otp_hash,
            )
        )
        with self.assertRaises(Exception):
            ensure_otp_request_allowed(
                attempts=OTP_MAX_ATTEMPTS,
                max_attempts=OTP_MAX_ATTEMPTS,
                resend_available_at=None,
                now_utc=now_utc,
            )

        with self.assertRaises(OrderAlreadyAcceptedException):
            ensure_consumer_can_cancel("ACCEPTED")

        with self.assertRaises(UserSuspendedException):
            StrikePolicy.ensure_not_suspended(
                strike_count=3,
                suspended_until=now_utc + timedelta(days=2),
                now_utc=now_utc,
            )
        with self.assertRaises(UserSuspendedException):
            StrikePolicy.ensure_not_suspended(
                strike_count=3,
                suspended_until=None,
                now_utc=now_utc,
            )
        ensure_no_show_eligible(
            current_status="READY",
            target_ready_by_time=now_utc - timedelta(minutes=20),
            now_utc=now_utc,
        )


@override_settings(
    SUPABASE_JWT_SECRET=TEST_JWT_SECRET,
    SUPABASE_URL="",
    OTP_HMAC_SECRET="test-otp-hmac-secret",
    SECURE_SSL_REDIRECT=False,
)
class ConsumerAndCanteenAdminAPITests(APITestCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        is_postgres = connection.vendor == "postgresql"
        with connection.cursor() as cursor:
            for stmt in _build_ddl_statements(is_postgres):
                cursor.execute(stmt)

    def setUp(self) -> None:
        self.tenant_id = uuid.uuid4()
        self.other_tenant_id = uuid.uuid4()
        self.canteen_id = uuid.uuid4()
        self.other_canteen_id = uuid.uuid4()
        self.student_id = uuid.uuid4()
        self.admin_id = uuid.uuid4()
        self.other_admin_id = uuid.uuid4()

        self.tenant = PublicTenant.objects.create(
            id=self.tenant_id,
            name="Alpha University",
            slug="alpha-uni",
            is_active=True,
        )
        PublicTenantSettings.objects.create(
            id=uuid.uuid4(),
            tenant=self.tenant,
            display_name="Alpha Eats",
            primary_color="#1B365D",
            timezone="Asia/Kolkata",
        )
        self.canteen = PublicCanteen.objects.create(
            id=self.canteen_id,
            tenant_id=self.tenant_id,
            name="North Canteen",
            is_active=True,
        )
        PublicCanteen.objects.create(
            id=self.other_canteen_id,
            tenant_id=self.tenant_id,
            name="South Canteen",
            is_active=True,
        )
        PublicProfile.objects.create(
            id=self.student_id,
            name="Student One",
            role="STUDENT",
            tenant_id=self.tenant_id,
            must_change_password=False,
        )
        PublicProfile.objects.create(
            id=self.admin_id,
            name="Canteen Admin",
            role="CANTEEN_ADMIN",
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            must_change_password=False,
        )
        PublicProfile.objects.create(
            id=self.other_admin_id,
            name="Other Canteen Admin",
            role="CANTEEN_ADMIN",
            tenant_id=self.tenant_id,
            canteen_id=self.other_canteen_id,
            must_change_password=False,
        )

        self.student_headers = {
            "HTTP_AUTHORIZATION": f"Bearer {_make_jwt(self.student_id, 'student@alpha.edu')}",
            "HTTP_X_TENANT_SLUG": "alpha-uni",
        }
        self.admin_headers = {
            "HTTP_AUTHORIZATION": f"Bearer {_make_jwt(self.admin_id, 'cadmin@alpha.edu')}",
            "HTTP_X_TENANT_SLUG": "alpha-uni",
        }
        self.other_admin_headers = {
            "HTTP_AUTHORIZATION": f"Bearer {_make_jwt(self.other_admin_id, 'other@alpha.edu')}",
            "HTTP_X_TENANT_SLUG": "alpha-uni",
        }

    def tearDown(self) -> None:
        for model in (
            PublicStrikeAudit,
            PublicUserNotification,
            PublicUserDevice,
            PublicUserFavorite,
            PublicItemReview,
            PublicOrderSecurityAuditLog,
            PublicOrderOtpChallenge,
            PublicOrderItem,
            PublicOrder,
            PublicMenuItem,
            PublicInvDailyFood,
            PublicInvTransaction,
            PublicInvProduct,
            PublicCanteenTaxConfig,
            PublicLunchSlotConfig,
            PublicAdminProvisioningAuditLog,
            PublicCanteen,
            PublicProfile,
            PublicTenantSettings,
            PublicTenant,
        ):
            model.objects.all().delete()

    def test_prd_3b_menu_inventory_schedule_tax_and_cross_canteen_rbac(self) -> None:
        # Student forbidden on canteen admin write route
        r_forbidden = self.client.post(
            f"/api/v1/canteens/{self.canteen_id}/items",
            {"name": "Unauthorized Item", "price": "10.00", "veg_non_veg": "VEG", "category": "Snacks"},
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r_forbidden.status_code, status.HTTP_403_FORBIDDEN)

        # Cross-canteen admin forbidden on canteen admin routes
        r_cross = self.client.get(f"/api/v1/canteens/{self.canteen_id}/schedule", **self.other_admin_headers)
        self.assertEqual(r_cross.status_code, status.HTTP_403_FORBIDDEN)
        r_cross_post = self.client.post(
            f"/api/v1/canteens/{self.canteen_id}/items",
            {"name": "Cross Canteen Item", "price": "10.00", "veg_non_veg": "VEG", "category": "Snacks"},
            format="json",
            **self.other_admin_headers,
        )
        self.assertEqual(r_cross_post.status_code, status.HTTP_403_FORBIDDEN)

        # Create inventory product
        r_prod = self.client.post(
            f"/api/v1/canteens/{self.canteen_id}/inventory/products",
            {
                "product_name": "Samosa Patty",
                "product_type": "PREPARED",
                "selling_price": "25.00",
                "current_stock": 2,
                "min_stock": 1,
            },
            format="json",
            **self.admin_headers,
        )
        self.assertEqual(r_prod.status_code, status.HTTP_201_CREATED)
        product_id = r_prod.data["id"]

        # Create menu item linked to product
        r_item = self.client.post(
            f"/api/v1/canteens/{self.canteen_id}/items",
            {
                "name": "Masala Samosa",
                "price": "25.00",
                "veg_non_veg": "VEG",
                "category": "Snacks",
                "prep_time_minutes": 10,
                "inv_product_id": product_id,
            },
            format="json",
            **self.admin_headers,
        )
        self.assertEqual(r_item.status_code, status.HTTP_201_CREATED)
        item_id = r_item.data["id"]

        # Wastage reduces stock to 0 -> auto-syncs menu_item.is_sold_out = True
        r_waste = self.client.post(
            f"/api/v1/canteens/{self.canteen_id}/inventory/movements",
            {"product_id": product_id, "transaction_type": "WASTAGE", "quantity": 2, "notes": "Spoiled"},
            format="json",
            **self.admin_headers,
        )
        self.assertEqual(r_waste.status_code, status.HTTP_201_CREATED)
        self.assertEqual(r_waste.data["product"]["current_stock"], 0)
        self.assertTrue(PublicMenuItem.objects.get(id=item_id).is_sold_out)

        # Negative stock rejected with 400 INSUFFICIENT_STOCK
        r_bad_stock = self.client.post(
            f"/api/v1/canteens/{self.canteen_id}/inventory/movements",
            {"product_id": product_id, "transaction_type": "WASTAGE", "quantity": 1},
            format="json",
            **self.admin_headers,
        )
        self.assertEqual(r_bad_stock.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(r_bad_stock.data["code"], "INSUFFICIENT_STOCK")

        # Stock in restores availability
        r_in = self.client.post(
            f"/api/v1/canteens/{self.canteen_id}/inventory/movements",
            {"product_id": product_id, "transaction_type": "STOCK_IN", "quantity": 5},
            format="json",
            **self.admin_headers,
        )
        self.assertEqual(r_in.status_code, status.HTTP_201_CREATED)
        self.assertFalse(PublicMenuItem.objects.get(id=item_id).is_sold_out)

        # Schedule & Tax config
        r_sched = self.client.put(
            f"/api/v1/canteens/{self.canteen_id}/schedule",
            {
                "is_lunch_enabled": True,
                "is_sunday_closed": True,
                "slot_mode": "FIXED",
                "service_start_time": "11:30",
                "service_end_time": "14:00",
                "slot_duration_minutes": 15,
                "default_slot_capacity": 10,
                "max_concurrent_orders": 20,
                "kitchen_parallelism": 4,
            },
            format="json",
            **self.admin_headers,
        )
        self.assertEqual(r_sched.status_code, status.HTTP_200_OK)
        self.assertEqual(r_sched.data["default_slot_capacity"], 10)
        self.assertEqual(r_sched.data["kitchen_parallelism"], 4)

        r_sched_get = self.client.get(
            f"/api/v1/canteens/{self.canteen_id}/schedule",
            **self.admin_headers,
        )
        self.assertEqual(r_sched_get.status_code, status.HTTP_200_OK)
        self.assertEqual(r_sched_get.data["default_slot_capacity"], 10)
        self.assertEqual(r_sched_get.data["kitchen_parallelism"], 4)

        r_tax = self.client.put(
            f"/api/v1/canteens/{self.canteen_id}/tax-config",
            {"gst_rate_percent": "5.00", "is_tax_inclusive": True, "gstin": "29ABCDE1234F1Z5"},
            format="json",
            **self.admin_headers,
        )
        self.assertEqual(r_tax.status_code, status.HTTP_200_OK)

        # Daily food & ledger
        r_df = self.client.post(
            f"/api/v1/canteens/{self.canteen_id}/inventory/daily-food",
            {"product_id": product_id, "record_date": "2026-12-03", "opening_quantity": 20, "wasted_quantity": 2},
            format="json",
            **self.admin_headers,
        )
        self.assertEqual(r_df.status_code, status.HTTP_200_OK)

        r_ledger = self.client.get(f"/api/v1/canteens/{self.canteen_id}/inventory/ledger", **self.admin_headers)
        self.assertEqual(r_ledger.status_code, status.HTTP_200_OK)
        self.assertEqual(r_ledger.data["count"], 2)

    def test_prd_1b_order_flow_idempotency_cancel_otp_and_reviews(self) -> None:
        fixed_ist = datetime(2026, 12, 3, 10, 30, tzinfo=IST)
        prod = PublicInvProduct.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            product_name="Thali Plate",
            product_type="PREPARED",
            selling_price=Decimal("80.00"),
            current_stock=3,
        )
        item = PublicMenuItem.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            name="Veg Thali",
            price=Decimal("80.00"),
            veg_non_veg="VEG",
            category="Meals",
            prep_time_minutes=12,
            inv_product_id=prod.id,
        )
        PublicLunchSlotConfig.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            service_start_time="11:30",
            service_end_time="14:00",
            slot_duration_minutes=15,
        )

        # Register device & add favorite
        r_dev = self.client.post(
            "/api/v1/accounts/devices",
            {"push_token": "ExponentPushToken[abc123]", "platform": "ANDROID"},
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r_dev.status_code, status.HTTP_200_OK)

        r_fav = self.client.post(
            "/api/v1/favorites/",
            {
                "favorite_type": "PRESET",
                "canteen_id": str(self.canteen_id),
                "preset_name": "My Lunch",
                "preset_items": [{"menu_item_id": str(item.id), "quantity": 1}],
            },
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r_fav.status_code, status.HTTP_201_CREATED)
        fav_id = r_fav.data["id"]

        fake_push = _FakePushGateway()
        with (
            patch("application.canteens.consumer_use_cases.datetime") as mock_c_dt,
            patch("application.orders.consumer_use_cases.datetime") as mock_o_dt,
            patch("interface.v1.views.build_use_cases") as mock_build,
            patch("interface.v1.orders.views.build_use_cases") as mock_orders_build,
        ):
            mock_c_dt.now.return_value = fixed_ist
            mock_c_dt.combine = datetime.combine
            mock_o_dt.now.return_value = fixed_ist
            mock_o_dt.combine = datetime.combine

            from interface.v1.container import build_use_cases as real_build

            mock_build.side_effect = lambda **kw: real_build(push_gateway=fake_push, **kw)
            mock_orders_build.side_effect = lambda **kw: real_build(push_gateway=fake_push, **kw)

            # Slots & Queue
            r_slots = self.client.get(
                f"/api/v1/canteens/{self.canteen_id}/slots?prep_minutes=12&date=2026-12-03",
                **self.student_headers,
            )
            self.assertEqual(r_slots.status_code, status.HTTP_200_OK)
            self.assertEqual(r_slots.data["next_feasible_slot"], "11:30")

            # Place order (qty 2 of 3)
            order_payload = {
                "canteen_id": str(self.canteen_id),
                "pickup_time": "12:00",
                "requested_pickup_time": "12:00",
                "is_takeaway": False,
                "idempotency_key": "idem-key-1",
                "items": [{"menu_item_id": str(item.id), "quantity": 2}],
            }
            r_order = self.client.post("/api/v1/orders/", order_payload, format="json", **self.student_headers)
            self.assertEqual(r_order.status_code, status.HTTP_201_CREATED)
            self.assertEqual(r_order.data["order_number"], 1)
            order_id = r_order.data["id"]
            self.assertEqual(PublicInvProduct.objects.get(id=prod.id).current_stock, 1)
            self.assertEqual(len(fake_push.sent), 1)

            # Idempotent retry returns same order without deducting stock again
            r_order_dup = self.client.post("/api/v1/orders/", order_payload, format="json", **self.student_headers)
            self.assertEqual(r_order_dup.status_code, status.HTTP_201_CREATED)
            self.assertEqual(r_order_dup.data["id"], order_id)
            self.assertEqual(PublicInvProduct.objects.get(id=prod.id).current_stock, 1)

            # Active orders
            r_active = self.client.get("/api/v1/orders/active", **self.student_headers)
            self.assertEqual(r_active.status_code, status.HTTP_200_OK)
            self.assertEqual(len(r_active.data["results"]), 1)

            # Reorder preview from PRESET
            r_prev = self.client.post(
                "/api/v1/orders/reorder/preview",
                {"source_type": "PRESET", "source_id": fav_id},
                format="json",
                **self.student_headers,
            )
            self.assertEqual(r_prev.status_code, status.HTTP_200_OK)
            self.assertTrue(r_prev.data["can_reorder"])

            # Cancel order restores stock
            r_cancel = self.client.post(
                f"/api/v1/orders/{order_id}/cancel",
                {"cancellation_reason": "Changed mind"},
                format="json",
                **self.student_headers,
            )
            self.assertEqual(r_cancel.status_code, status.HTTP_200_OK)
            self.assertEqual(r_cancel.data["status"], "CANCELLED")
            self.assertEqual(PublicInvProduct.objects.get(id=prod.id).current_stock, 3)

        # OTP Challenge & Cooldown on READY order
        ready_order = PublicOrder.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            user_id=self.student_id,
            order_number=2,
            status="READY",
            pickup_time="12:15",
            target_ready_by_time=datetime.now(dt_timezone.utc) - timedelta(minutes=20),
        )
        r_otp = self.client.post(f"/api/v1/orders/{ready_order.id}/request-otp", {}, format="json", **self.student_headers)
        self.assertEqual(r_otp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(r_otp.data["otp_code"]), 6)

        r_otp_cool = self.client.post(
            f"/api/v1/orders/{ready_order.id}/request-otp", {}, format="json", **self.student_headers
        )
        self.assertEqual(r_otp_cool.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
        self.assertEqual(r_otp_cool.data["code"], "OTP_COOLDOWN")

        # Reviews on COLLECTED order + Admin single-thread reply
        collected_order = PublicOrder.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            user_id=self.student_id,
            order_number=3,
            status="COLLECTED",
        )
        PublicOrderItem.objects.create(
            id=uuid.uuid4(),
            order_id=collected_order.id,
            menu_item_id=item.id,
            quantity=1,
            unit_price=Decimal("80.00"),
        )
        r_rev = self.client.post(
            "/api/v1/reviews/",
            {"order_id": str(collected_order.id), "reviews": [{"menu_item_id": str(item.id), "rating": 5, "feedback_text": "Great!"}]},
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r_rev.status_code, status.HTTP_201_CREATED)
        review_id = r_rev.data["results"][0]["id"]

        r_reply = self.client.post(
            f"/api/v1/reviews/{review_id}/reply",
            {"admin_reply": "Thank you!"},
            format="json",
            **self.admin_headers,
        )
        self.assertEqual(r_reply.status_code, status.HTTP_200_OK)

        r_reply2 = self.client.post(
            f"/api/v1/reviews/{review_id}/reply",
            {"admin_reply": "Second reply"},
            format="json",
            **self.admin_headers,
        )
        self.assertEqual(r_reply2.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(r_reply2.data["code"], "ALREADY_ANSWERED")

    def test_no_show_3_strikes_suspends_consumer_on_place_order(self) -> None:
        PublicProfile.objects.filter(id=self.student_id).update(strike_count=2)
        ready_order = PublicOrder.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            user_id=self.student_id,
            order_number=10,
            status="READY",
            target_ready_by_time=datetime.now(dt_timezone.utc) - timedelta(minutes=25),
        )
        r_ns = self.client.post(f"/api/v1/orders/{ready_order.id}/no-show", {}, format="json", **self.admin_headers)
        self.assertEqual(r_ns.status_code, status.HTTP_200_OK)
        self.assertEqual(r_ns.data["strikes_after"], 3)
        self.assertIsNotNone(r_ns.data["suspended_until"])
        self.assertEqual(PublicStrikeAudit.objects.count(), 1)

        # Suspended consumer reaches StrikePolicy on PlaceOrder -> 403 USER_SUSPENDED
        item = PublicMenuItem.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            name="Coffee",
            price=Decimal("20.00"),
            veg_non_veg="VEG",
            category="Beverages",
        )
        r_place = self.client.post(
            "/api/v1/orders/",
            {
                "canteen_id": str(self.canteen_id),
                "pickup_time": "12:00",
                "is_takeaway": True,
                "idempotency_key": "suspended-test",
                "items": [{"menu_item_id": str(item.id), "quantity": 1}],
            },
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r_place.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(r_place.data["code"], "USER_SUSPENDED")

        # Defensive strike_count >= 3 guard even if suspended_until is None
        PublicProfile.objects.filter(id=self.student_id).update(strike_count=3, suspended_until=None)
        r_place_no_ts = self.client.post(
            "/api/v1/orders/",
            {
                "canteen_id": str(self.canteen_id),
                "pickup_time": "12:00",
                "is_takeaway": True,
                "idempotency_key": "suspended-no-ts-test",
                "items": [{"menu_item_id": str(item.id), "quantity": 1}],
            },
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r_place_no_ts.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(r_place_no_ts.data["code"], "USER_SUSPENDED")

    def test_provision_canteen_staff(self) -> None:
        fake_auth = _FakeAuthGateway()
        with patch("interface.v1.views.build_use_cases") as mock_build:
            from interface.v1.container import build_use_cases as real_build

            mock_build.side_effect = lambda **kw: real_build(auth_gateway=fake_auth, **kw)
            r_prov = self.client.post(
                "/api/v1/accounts/provision-staff",
                {"name": "Counter Staff", "email": "staff1@alpha.edu", "password": "TempPassword123", "id_number": "STF01"},
                format="json",
                **self.admin_headers,
            )
        self.assertEqual(r_prov.status_code, status.HTTP_201_CREATED)
        self.assertEqual(r_prov.data["role"], "STAFF")
        self.assertTrue(r_prov.data["must_change_password"])

        r_list = self.client.get("/api/v1/accounts/staff", **self.admin_headers)
        self.assertEqual(r_list.status_code, status.HTTP_200_OK)
        self.assertEqual(len(r_list.data["results"]), 1)

    def test_consumer_read_canteens_and_menu_items_with_rbac(self) -> None:
        PublicCanteen.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            name="Inactive Canteen",
            is_active=False,
        )
        other_tenant_id = uuid.uuid4()
        PublicTenant.objects.create(
            id=other_tenant_id,
            name="Beta University",
            slug="beta-uni",
            is_active=True,
        )
        other_tenant_canteen_id = uuid.uuid4()
        PublicCanteen.objects.create(
            id=other_tenant_canteen_id,
            tenant_id=other_tenant_id,
            name="Beta Canteen",
            is_active=True,
        )
        available_item = PublicMenuItem.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            name="Veg Pulao",
            category="LUNCH",
            veg_non_veg="VEG",
            price=Decimal("70.00"),
            prep_time_minutes=10,
            is_sold_out=False,
        )
        PublicMenuItem.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            name="Sold Out Item",
            category="LUNCH",
            veg_non_veg="VEG",
            price=Decimal("40.00"),
            prep_time_minutes=10,
            is_sold_out=True,
        )

        # Student can list active canteens in their own tenant
        r_canteens = self.client.get("/api/v1/canteens/", **self.student_headers)
        self.assertEqual(r_canteens.status_code, status.HTTP_200_OK)
        names = [c["name"] for c in r_canteens.data["results"]]
        self.assertIn("North Canteen", names)
        self.assertNotIn("Inactive Canteen", names)
        self.assertNotIn("Beta Canteen", names)

        # Student cannot create a canteen
        r_create_canteen = self.client.post(
            "/api/v1/canteens/",
            {"name": "Unauthorized Canteen"},
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r_create_canteen.status_code, status.HTTP_403_FORBIDDEN)

        # Student cannot list canteens for another tenant via X-Tenant-Slug
        r_cross_tenant_canteens = self.client.get(
            "/api/v1/canteens/",
            HTTP_AUTHORIZATION=self.student_headers["HTTP_AUTHORIZATION"],
            HTTP_X_TENANT_SLUG="beta-uni",
        )
        self.assertEqual(r_cross_tenant_canteens.status_code, status.HTTP_403_FORBIDDEN)

        # Student can browse available menu items for a canteen in their tenant
        r_items = self.client.get(
            f"/api/v1/canteens/{self.canteen_id}/items/",
            **self.student_headers,
        )
        self.assertEqual(r_items.status_code, status.HTTP_200_OK)
        item_ids = [str(it["id"]) for it in r_items.data["results"]]
        self.assertEqual(item_ids, [str(available_item.id)])

        # Student cannot create menu items
        r_create_item = self.client.post(
            f"/api/v1/canteens/{self.canteen_id}/items/",
            {"name": "Illegal Item", "price": "50.00", "category": "LUNCH"},
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r_create_item.status_code, status.HTTP_403_FORBIDDEN)

        # Student cannot read menu items from a canteen in another tenant
        r_cross_items = self.client.get(
            f"/api/v1/canteens/{other_tenant_canteen_id}/items/",
            **self.student_headers,
        )
        self.assertEqual(r_cross_items.status_code, status.HTTP_403_FORBIDDEN)

    def test_consumer_order_history_filtering_and_isolation(self) -> None:
        other_student_id = uuid.uuid4()
        teacher_id = uuid.uuid4()
        other_tenant_canteen_id = uuid.uuid4()
        PublicTenant.objects.create(
            id=self.other_tenant_id,
            name="Beta University",
            slug="beta-uni",
            is_active=True,
        )
        PublicCanteen.objects.create(
            id=other_tenant_canteen_id,
            tenant_id=self.other_tenant_id,
            name="Beta Canteen",
            is_active=True,
        )
        PublicProfile.objects.create(
            id=other_student_id,
            name="Other Student",
            role="STUDENT",
            tenant_id=self.tenant_id,
            must_change_password=False,
        )
        PublicProfile.objects.create(
            id=teacher_id,
            name="Teacher One",
            role="TEACHER",
            tenant_id=self.tenant_id,
            must_change_password=False,
        )

        menu_item = PublicMenuItem.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            name="Masala Dosa",
            price=Decimal("60.00"),
            veg_non_veg="VEG",
            category="Breakfast",
            prep_time_minutes=10,
        )

        now = datetime.now(dt_timezone.utc)
        # Past orders for self.student_id in self.tenant_id (oldest -> newest)
        collected_order = PublicOrder.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            user_id=self.student_id,
            order_number=101,
            status="COLLECTED",
            pickup_time="12:00",
            created_at=now - timedelta(hours=3),
        )
        PublicOrderItem.objects.create(
            id=uuid.uuid4(),
            order_id=collected_order.id,
            menu_item_id=menu_item.id,
            quantity=2,
            unit_price=Decimal("60.00"),
        )
        cancelled_order = PublicOrder.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            user_id=self.student_id,
            order_number=102,
            status="CANCELLED",
            pickup_time="12:15",
            cancellation_reason="Changed plans",
            created_at=now - timedelta(hours=2),
        )
        no_show_order = PublicOrder.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            user_id=self.student_id,
            order_number=103,
            status="NO_SHOW",
            pickup_time="12:30",
            created_at=now - timedelta(hours=1),
        )

        # Excluded statuses for self.student_id
        for idx, excluded_status in enumerate(("PLACED", "ACCEPTED", "PREPARING", "READY", "REJECTED"), start=1):
            PublicOrder.objects.create(
                id=uuid.uuid4(),
                tenant_id=self.tenant_id,
                canteen_id=self.canteen_id,
                user_id=self.student_id,
                order_number=200 + idx,
                status=excluded_status,
                pickup_time="13:00",
                created_at=now - timedelta(minutes=idx),
            )

        # Another user's past order in the same tenant (must be excluded)
        PublicOrder.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            user_id=other_student_id,
            order_number=301,
            status="COLLECTED",
            pickup_time="12:00",
            created_at=now,
        )

        # Same user's past order in another tenant (must be excluded)
        PublicOrder.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.other_tenant_id,
            canteen_id=other_tenant_canteen_id,
            user_id=self.student_id,
            order_number=401,
            status="COLLECTED",
            pickup_time="12:00",
            created_at=now,
        )

        r_hist = self.client.get("/api/v1/orders/history/", **self.student_headers)
        self.assertEqual(r_hist.status_code, status.HTTP_200_OK)
        results = r_hist.data["results"]
        self.assertEqual(
            [o["id"] for o in results],
            [no_show_order.id, cancelled_order.id, collected_order.id],
        )
        self.assertEqual([o["status"] for o in results], ["NO_SHOW", "CANCELLED", "COLLECTED"])

        # Verify line-item serialization matches orders/active shape
        collected_payload = results[2]
        self.assertEqual(len(collected_payload["items"]), 1)
        self.assertEqual(collected_payload["items"][0]["menu_item_id"], menu_item.id)
        self.assertEqual(collected_payload["items"][0]["quantity"], 2)
        self.assertEqual(collected_payload["items"][0]["unit_price"], "60.00")

        # Teacher is also allowed to access their own order history
        teacher_headers = {
            "HTTP_AUTHORIZATION": f"Bearer {_make_jwt(teacher_id, 'teacher@alpha.edu')}",
            "HTTP_X_TENANT_SLUG": "alpha-uni",
        }
        r_teacher = self.client.get("/api/v1/orders/history/", **teacher_headers)
        self.assertEqual(r_teacher.status_code, status.HTTP_200_OK)
        self.assertEqual(r_teacher.data["results"], [])

        # Canteen admin is forbidden on consumer order history endpoint
        r_admin = self.client.get("/api/v1/orders/history/", **self.admin_headers)
        self.assertEqual(r_admin.status_code, status.HTTP_403_FORBIDDEN)

        # Cross-tenant header is forbidden
        r_cross_tenant = self.client.get(
            "/api/v1/orders/history/",
            HTTP_AUTHORIZATION=self.student_headers["HTTP_AUTHORIZATION"],
            HTTP_X_TENANT_SLUG="beta-uni",
        )
        self.assertEqual(r_cross_tenant.status_code, status.HTTP_403_FORBIDDEN)
