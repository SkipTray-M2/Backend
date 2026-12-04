"""Unit and API integration tests for One-Tap Reorder Preview & Execution (PRD 1B — Dev 2)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone as dt_timezone
from decimal import Decimal
from unittest.mock import MagicMock, patch
import uuid

from django.db import connection
from django.test import SimpleTestCase, override_settings
import jwt
from rest_framework import status
from rest_framework.test import APITestCase

from application.orders.consumer_use_cases import PlaceOrderCommand
from application.orders.reorder import OneTapReorderPreviewUseCase, OneTapReorderUseCase
from domain.canteens.entities import resolve_effective_special
from domain.canteens.scheduling import IST
from domain.common.exceptions import (
    ForbiddenDomainException,
    NotFoundDomainException,
    ValidationDomainException,
)
from infrastructure.persistence.models import (
    PublicCanteen,
    PublicInvProduct,
    PublicLunchSlotConfig,
    PublicMenuItem,
    PublicOrder,
    PublicOrderItem,
    PublicProfile,
    PublicTenant,
    PublicTenantSettings,
    PublicUserFavorite,
    PublicUserNotification,
)
from infrastructure.persistence.repositories import DjangoMenuRepository
from interface.v1.tests import TEST_JWT_SECRET, _build_ddl_statements


def _make_jwt(user_id: uuid.UUID, email: str = "student@alpha.edu") -> str:
    now = datetime.now(dt_timezone.utc)
    payload = {
        "sub": str(user_id),
        "email": email,
        "aud": "authenticated",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(hours=1)).timestamp()),
    }
    return jwt.encode(payload, TEST_JWT_SECRET, algorithm="HS256")


class OneTapReorderUnitTests(SimpleTestCase):
    def test_delegates_to_place_order_with_exclusions_and_auto_slot(self) -> None:
        tenant_id = uuid.uuid4()
        user_id = uuid.uuid4()
        canteen_id = uuid.uuid4()
        order_id = uuid.uuid4()
        item1 = uuid.uuid4()
        item2 = uuid.uuid4()
        fixed_ist = datetime(2026, 12, 3, 10, 30, tzinfo=IST)

        order_repo = MagicMock()
        order_repo.get_order_by_id.return_value = {
            "id": order_id,
            "tenant_id": tenant_id,
            "canteen_id": canteen_id,
            "user_id": user_id,
            "status": "COLLECTED",
            "items": [
                {"menu_item_id": item1, "quantity": 1, "unit_price": "50.00"},
                {"menu_item_id": item2, "quantity": 2, "unit_price": "20.00"},
            ],
        }
        favorite_repo = MagicMock()
        menu_repo = MagicMock()
        menu_repo.get_menu_items_by_ids.return_value = [
            {"id": item1, "prep_time_minutes": 10},
        ]
        canteen_repo = MagicMock()
        canteen_repo.get_lunch_slot_config.return_value = {
            "is_lunch_enabled": True,
            "is_sunday_closed": True,
            "slot_mode": "FIXED",
            "service_start_time": "11:30",
            "service_end_time": "14:00",
            "slot_duration_minutes": 15,
            "custom_slots": [],
            "disabled_slots": [],
            "slot_capacities": {},
            "default_slot_capacity": 20,
            "max_concurrent_orders": 30,
            "min_notice_minutes": 10,
            "order_cutoff_minutes": 5,
            "kitchen_parallelism": 3,
        }
        canteen_repo.get_slot_order_counts.return_value = {}
        canteen_repo.count_concurrent_active_orders.return_value = 0
        canteen_repo.get_canteen.return_value = {"id": canteen_id, "tenant_id": tenant_id, "is_active": True}

        place_order_uc = MagicMock()
        place_order_uc.execute.return_value = {"id": str(uuid.uuid4()), "status": "PLACED"}

        reorder_uc = OneTapReorderUseCase(
            order_repo, favorite_repo, menu_repo, canteen_repo, place_order_uc
        )
        result = reorder_uc.execute(
            tenant_id=tenant_id,
            user_id=user_id,
            source_type="ORDER",
            source_id=order_id,
            pickup_time="   ",
            is_takeaway=True,
            exclude_item_ids=[item2],
            idempotency_key="reorder-idem-1",
            now_ist=fixed_ist,
        )

        self.assertEqual(result["status"], "PLACED")
        place_order_uc.execute.assert_called_once()
        cmd = place_order_uc.execute.call_args.args[0]
        self.assertIsInstance(cmd, PlaceOrderCommand)
        self.assertEqual(cmd.canteen_id, canteen_id)
        self.assertEqual(cmd.pickup_time, "11:30")
        self.assertTrue(cmd.is_takeaway)
        self.assertEqual(cmd.idempotency_key, "reorder-idem-1")
        self.assertEqual(len(cmd.items), 1)
        self.assertEqual(cmd.items[0].menu_item_id, item1)
        self.assertEqual(cmd.items[0].quantity, 1)

        # Inactive canteen disables preview can_reorder
        canteen_repo.get_canteen.return_value = {"id": canteen_id, "tenant_id": tenant_id, "is_active": False}
        menu_repo.get_menu_items_by_ids.return_value = [
            {"id": item1, "name": "Dosa", "price": "55.00", "is_sold_out": False, "prep_time_minutes": 10},
            {"id": item2, "name": "Chai", "price": "20.00", "is_sold_out": False, "prep_time_minutes": 5},
        ]
        preview_uc = OneTapReorderPreviewUseCase(order_repo, favorite_repo, menu_repo, canteen_repo)
        preview = preview_uc.execute(
            tenant_id=tenant_id,
            user_id=user_id,
            source_type="ORDER",
            source_id=order_id,
            now_ist=fixed_ist,
        )
        self.assertFalse(preview["can_reorder"])
        self.assertIsNone(preview["next_feasible_slot"])

        # Source ownership / status / missing idempotency validations
        order_repo.get_order_by_id.return_value["user_id"] = uuid.uuid4()
        with self.assertRaises(ForbiddenDomainException):
            preview_uc.execute(tenant_id=tenant_id, user_id=user_id, source_type="ORDER", source_id=order_id)

        order_repo.get_order_by_id.return_value["user_id"] = user_id
        order_repo.get_order_by_id.return_value["status"] = "PREPARING"
        with self.assertRaises(ValidationDomainException) as st_ctx:
            preview_uc.execute(tenant_id=tenant_id, user_id=user_id, source_type="ORDER", source_id=order_id)
        self.assertEqual(st_ctx.exception.code, "ORDER_NOT_COLLECTED")

        with self.assertRaises(ValidationDomainException) as id_ctx:
            reorder_uc.execute(
                tenant_id=tenant_id,
                user_id=user_id,
                source_type="ORDER",
                source_id=order_id,
                pickup_time="12:00",
                is_takeaway=False,
                exclude_item_ids=[],
                idempotency_key="   ",
            )
        self.assertEqual(id_ctx.exception.code, "MISSING_IDEMPOTENCY_KEY")

    def test_expired_special_downgraded_in_reorder_preview_and_execute(self) -> None:
        tenant_id = uuid.uuid4()
        user_id = uuid.uuid4()
        canteen_id = uuid.uuid4()
        order_id = uuid.uuid4()
        item1 = uuid.uuid4()
        fixed_ist = datetime(2026, 12, 3, 10, 30, tzinfo=IST)
        past_utc = fixed_ist.astimezone(dt_timezone.utc) - timedelta(minutes=5)

        eff, tag = resolve_effective_special(
            is_special=True,
            special_tag="Chef Special",
            special_expires_at=past_utc,
            now_utc=fixed_ist.astimezone(dt_timezone.utc),
        )
        self.assertFalse(eff)
        self.assertIsNone(tag)

        order_repo = MagicMock()
        order_repo.get_order_by_id.return_value = {
            "id": order_id,
            "tenant_id": tenant_id,
            "canteen_id": canteen_id,
            "user_id": user_id,
            "status": "COLLECTED",
            "items": [{"menu_item_id": item1, "quantity": 1, "unit_price": "75.00"}],
        }
        expired_row = {
            "id": item1,
            "name": "Special Biryani",
            "price": "75.00",
            "is_sold_out": False,
            "is_special": True,
            "special_tag": "Chef Special",
            "special_expires_at": past_utc,
            "prep_time_minutes": 10,
        }
        menu_repo = MagicMock()
        menu_repo.get_menu_items_by_ids.return_value = [expired_row]
        canteen_repo = MagicMock()
        canteen_repo.get_lunch_slot_config.return_value = {
            "is_lunch_enabled": True,
            "is_sunday_closed": True,
            "slot_mode": "FIXED",
            "service_start_time": "11:30",
            "service_end_time": "14:00",
            "slot_duration_minutes": 15,
            "custom_slots": [],
            "disabled_slots": [],
            "slot_capacities": {},
            "default_slot_capacity": 20,
            "max_concurrent_orders": 30,
            "min_notice_minutes": 10,
            "order_cutoff_minutes": 5,
            "kitchen_parallelism": 3,
        }
        canteen_repo.get_slot_order_counts.return_value = {}
        canteen_repo.count_concurrent_active_orders.return_value = 0
        canteen_repo.get_canteen.return_value = {"id": canteen_id, "tenant_id": tenant_id, "is_active": True}

        preview_uc = OneTapReorderPreviewUseCase(order_repo, MagicMock(), menu_repo, canteen_repo)
        preview = preview_uc.execute(
            tenant_id=tenant_id,
            user_id=user_id,
            source_type="ORDER",
            source_id=order_id,
            now_ist=fixed_ist,
        )
        self.assertTrue(preview["can_reorder"])
        self.assertFalse(preview["items"][0]["is_special"])
        self.assertIsNone(preview["items"][0]["special_tag"])
        self.assertEqual(preview["items"][0]["current_unit_price"], "75.00")

        place_order_uc = MagicMock()
        place_order_uc.execute.return_value = {"id": str(uuid.uuid4()), "status": "PLACED"}
        reorder_uc = OneTapReorderUseCase(
            order_repo, MagicMock(), menu_repo, canteen_repo, place_order_uc
        )
        reorder_uc.execute(
            tenant_id=tenant_id,
            user_id=user_id,
            source_type="ORDER",
            source_id=order_id,
            pickup_time="12:00",
            is_takeaway=False,
            exclude_item_ids=[],
            idempotency_key="expired-special-idem",
            now_ist=fixed_ist,
        )
        self.assertFalse(expired_row["is_special"])
        self.assertIsNone(expired_row["special_tag"])


@override_settings(
    SUPABASE_JWT_SECRET=TEST_JWT_SECRET,
    SUPABASE_URL="",
    SECURE_SSL_REDIRECT=False,
)
class OneTapReorderAPITests(APITestCase):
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
        self.student_id = uuid.uuid4()
        self.other_student_id = uuid.uuid4()
        self.other_tenant_student_id = uuid.uuid4()

        self.tenant = PublicTenant.objects.create(id=self.tenant_id, name="Alpha U", slug="alpha-uni", is_active=True)
        self.other_tenant = PublicTenant.objects.create(
            id=self.other_tenant_id, name="Beta U", slug="beta-uni", is_active=True
        )
        PublicTenantSettings.objects.create(id=uuid.uuid4(), tenant=self.tenant, display_name="Alpha")
        PublicTenantSettings.objects.create(id=uuid.uuid4(), tenant=self.other_tenant, display_name="Beta")

        PublicCanteen.objects.create(id=self.canteen_id, tenant_id=self.tenant_id, name="Main", is_active=True)
        PublicLunchSlotConfig.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            service_start_time="11:30",
            service_end_time="14:00",
            slot_duration_minutes=15,
        )

        PublicProfile.objects.create(
            id=self.student_id, name="Student One", role="STUDENT", tenant_id=self.tenant_id, must_change_password=False
        )
        PublicProfile.objects.create(
            id=self.other_student_id,
            name="Student Two",
            role="TEACHER",
            tenant_id=self.tenant_id,
            must_change_password=False,
        )
        PublicProfile.objects.create(
            id=self.other_tenant_student_id,
            name="Beta Student",
            role="STUDENT",
            tenant_id=self.other_tenant_id,
            must_change_password=False,
        )

        self.prod = PublicInvProduct.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            product_name="Dosa Batter",
            product_type="PREPARED",
            selling_price=Decimal("60.00"),
            current_stock=5,
        )
        self.item_price_changed = PublicMenuItem.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            name="Masala Dosa",
            price=Decimal("60.00"),
            veg_non_veg="VEG",
            category="Meals",
            prep_time_minutes=10,
            inv_product_id=self.prod.id,
        )
        self.item_sold_out = PublicMenuItem.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            name="Samosa",
            price=Decimal("25.00"),
            veg_non_veg="VEG",
            category="Snacks",
            prep_time_minutes=8,
            is_sold_out=True,
        )

        self.collected_order = PublicOrder.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            user_id=self.student_id,
            order_number=1,
            status="COLLECTED",
            pickup_time="12:00",
        )
        PublicOrderItem.objects.create(
            id=uuid.uuid4(),
            order_id=self.collected_order.id,
            menu_item_id=self.item_price_changed.id,
            quantity=2,
            unit_price=Decimal("50.00"),
        )
        PublicOrderItem.objects.create(
            id=uuid.uuid4(),
            order_id=self.collected_order.id,
            menu_item_id=self.item_sold_out.id,
            quantity=1,
            unit_price=Decimal("25.00"),
        )

        self.placed_order = PublicOrder.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            user_id=self.student_id,
            order_number=2,
            status="PLACED",
            pickup_time="12:15",
        )
        PublicOrderItem.objects.create(
            id=uuid.uuid4(),
            order_id=self.placed_order.id,
            menu_item_id=self.item_price_changed.id,
            quantity=1,
            unit_price=Decimal("60.00"),
        )

        self.preset = PublicUserFavorite.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            user_id=self.student_id,
            canteen_id=self.canteen_id,
            favorite_type="PRESET",
            preset_name="Morning Combo",
            preset_items=[{"menu_item_id": str(self.item_price_changed.id), "quantity": 1}],
        )

        self.student_headers = {
            "HTTP_AUTHORIZATION": f"Bearer {_make_jwt(self.student_id, 's1@alpha.edu')}",
            "HTTP_X_TENANT_SLUG": "alpha-uni",
        }
        self.other_student_headers = {
            "HTTP_AUTHORIZATION": f"Bearer {_make_jwt(self.other_student_id, 's2@alpha.edu')}",
            "HTTP_X_TENANT_SLUG": "alpha-uni",
        }
        self.other_tenant_headers = {
            "HTTP_AUTHORIZATION": f"Bearer {_make_jwt(self.other_tenant_student_id, 'b@beta.edu')}",
            "HTTP_X_TENANT_SLUG": "beta-uni",
        }

    def tearDown(self) -> None:
        for model in (
            PublicUserNotification,
            PublicUserFavorite,
            PublicOrderItem,
            PublicOrder,
            PublicMenuItem,
            PublicInvProduct,
            PublicLunchSlotConfig,
            PublicCanteen,
            PublicProfile,
            PublicTenantSettings,
            PublicTenant,
        ):
            model.objects.all().delete()

    def test_reorder_preview_and_execute_from_order_and_preset(self) -> None:
        fixed_ist = datetime(2026, 12, 3, 10, 30, tzinfo=IST)
        with patch("application.orders.consumer_use_cases.datetime") as mock_dt:
            mock_dt.now.return_value = fixed_ist
            mock_dt.combine = datetime.combine

            # 1. ORDER preview detects price change, sold-out item, and next_feasible_slot
            r_prev = self.client.post(
                "/api/v1/orders/reorder/preview",
                {"source_type": "ORDER", "source_id": str(self.collected_order.id)},
                format="json",
                **self.student_headers,
            )
            self.assertEqual(r_prev.status_code, status.HTTP_200_OK)
            self.assertTrue(r_prev.data["can_reorder"])
            self.assertEqual(r_prev.data["next_feasible_slot"], "11:30")
            by_id = {str(i["menu_item_id"]): i for i in r_prev.data["items"]}
            self.assertTrue(by_id[str(self.item_price_changed.id)]["price_changed"])
            self.assertEqual(by_id[str(self.item_price_changed.id)]["previous_unit_price"], "50.00")
            self.assertEqual(by_id[str(self.item_price_changed.id)]["current_unit_price"], "60.00")
            self.assertTrue(by_id[str(self.item_sold_out.id)]["is_sold_out"])

            # 2. Reorder without excluding sold-out item -> 409 ITEM_SOLD_OUT from PlaceOrder
            r_sold = self.client.post(
                "/api/v1/orders/reorder",
                {
                    "source_type": "ORDER",
                    "source_id": str(self.collected_order.id),
                    "is_takeaway": False,
                    "idempotency_key": "reorder-sold-out",
                },
                format="json",
                **self.student_headers,
            )
            self.assertEqual(r_sold.status_code, status.HTTP_409_CONFLICT)
            self.assertEqual(r_sold.data["code"], "ITEM_SOLD_OUT")

            # 3. Reorder excluding sold-out item + explicit slot -> delegates to PlaceOrder & deducts stock
            reorder_payload = {
                "source_type": "ORDER",
                "source_id": str(self.collected_order.id),
                "pickup_time": "12:30",
                "is_takeaway": True,
                "exclude_item_ids": [str(self.item_sold_out.id)],
                "idempotency_key": "reorder-ok-1",
            }
            r_exec = self.client.post("/api/v1/orders/reorder", reorder_payload, format="json", **self.student_headers)
            self.assertEqual(r_exec.status_code, status.HTTP_201_CREATED)
            self.assertEqual(r_exec.data["pickup_time"], "12:30")
            self.assertEqual(len(r_exec.data["items"]), 1)
            self.assertEqual(PublicInvProduct.objects.get(id=self.prod.id).current_stock, 3)

            # Idempotent retry returns same order without double-deducting stock
            r_dup = self.client.post("/api/v1/orders/reorder", reorder_payload, format="json", **self.student_headers)
            self.assertEqual(r_dup.status_code, status.HTTP_201_CREATED)
            self.assertEqual(r_dup.data["id"], r_exec.data["id"])
            self.assertEqual(PublicInvProduct.objects.get(id=self.prod.id).current_stock, 3)

            # 4. Reorder from PRESET with automatic slot selection
            r_preset_exec = self.client.post(
                "/api/v1/orders/reorder",
                {
                    "source_type": "PRESET",
                    "source_id": str(self.preset.id),
                    "is_takeaway": False,
                    "idempotency_key": "reorder-preset-1",
                },
                format="json",
                **self.student_headers,
            )
            self.assertEqual(r_preset_exec.status_code, status.HTTP_201_CREATED)
            self.assertEqual(r_preset_exec.data["pickup_time"], "11:30")
            self.assertEqual(PublicInvProduct.objects.get(id=self.prod.id).current_stock, 2)

            # Excluding all items -> 400 EMPTY_ORDER
            r_empty = self.client.post(
                "/api/v1/orders/reorder",
                {
                    "source_type": "PRESET",
                    "source_id": str(self.preset.id),
                    "is_takeaway": False,
                    "exclude_item_ids": [str(self.item_price_changed.id)],
                    "idempotency_key": "reorder-empty",
                },
                format="json",
                **self.student_headers,
            )
            self.assertEqual(r_empty.status_code, status.HTTP_400_BAD_REQUEST)
            self.assertEqual(r_empty.data["code"], "EMPTY_ORDER")

    def test_reorder_authorization_status_and_tenant_isolation(self) -> None:
        # Non-COLLECTED order -> 400 ORDER_NOT_COLLECTED
        r_not_col = self.client.post(
            "/api/v1/orders/reorder/preview",
            {"source_type": "ORDER", "source_id": str(self.placed_order.id)},
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r_not_col.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(r_not_col.data["code"], "ORDER_NOT_COLLECTED")

        # Another consumer's order -> 403 FORBIDDEN
        r_other_user = self.client.post(
            "/api/v1/orders/reorder/preview",
            {"source_type": "ORDER", "source_id": str(self.collected_order.id)},
            format="json",
            **self.other_student_headers,
        )
        self.assertEqual(r_other_user.status_code, status.HTTP_403_FORBIDDEN)

        # Cross-tenant order -> 404 ORDER_NOT_FOUND
        r_cross_tenant = self.client.post(
            "/api/v1/orders/reorder/preview",
            {"source_type": "ORDER", "source_id": str(self.collected_order.id)},
            format="json",
            **self.other_tenant_headers,
        )
        self.assertEqual(r_cross_tenant.status_code, status.HTTP_404_NOT_FOUND)

        # Another user's PRESET -> 404 PRESET_NOT_FOUND
        r_other_preset = self.client.post(
            "/api/v1/orders/reorder/preview",
            {"source_type": "PRESET", "source_id": str(self.preset.id)},
            format="json",
            **self.other_student_headers,
        )
        self.assertEqual(r_other_preset.status_code, status.HTTP_404_NOT_FOUND)

    def test_expired_special_auto_downgrade_in_menu_repo_and_reorder_api(self) -> None:
        past_exp = datetime.now(dt_timezone.utc) - timedelta(minutes=15)
        expired_special = PublicMenuItem.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            name="Special Khichdi",
            price=Decimal("75.00"),
            veg_non_veg="VEG",
            category="Meals",
            prep_time_minutes=10,
            is_special=True,
            special_tag="Chef Special",
            special_expires_at=past_exp,
        )
        prior_order = PublicOrder.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            user_id=self.student_id,
            order_number=99,
            status="COLLECTED",
            pickup_time="12:00",
        )
        PublicOrderItem.objects.create(
            id=uuid.uuid4(),
            order_id=prior_order.id,
            menu_item_id=expired_special.id,
            quantity=1,
            unit_price=Decimal("75.00"),
        )

        # Repository read auto-downgrades expired special without mutating base price
        items_by_id = {
            item["id"]: item for item in DjangoMenuRepository().list_menu_items(self.canteen_id)
        }
        self.assertFalse(items_by_id[expired_special.id]["is_special"])
        self.assertIsNone(items_by_id[expired_special.id]["special_tag"])
        self.assertEqual(items_by_id[expired_special.id]["price"], "75.00")

        fixed_ist = datetime(2026, 12, 3, 10, 30, tzinfo=IST)
        with patch("application.orders.consumer_use_cases.datetime") as mock_dt:
            mock_dt.now.return_value = fixed_ist
            mock_dt.combine = datetime.combine

            r_prev = self.client.post(
                "/api/v1/orders/reorder/preview",
                {"source_type": "ORDER", "source_id": str(prior_order.id)},
                format="json",
                **self.student_headers,
            )
            self.assertEqual(r_prev.status_code, status.HTTP_200_OK)
            self.assertFalse(r_prev.data["items"][0]["is_special"])
            self.assertIsNone(r_prev.data["items"][0]["special_tag"])
            self.assertEqual(r_prev.data["items"][0]["current_unit_price"], "75.00")

            r_exec = self.client.post(
                "/api/v1/orders/reorder",
                {
                    "source_type": "ORDER",
                    "source_id": str(prior_order.id),
                    "pickup_time": "12:30",
                    "is_takeaway": False,
                    "idempotency_key": "expired-special-api-1",
                },
                format="json",
                **self.student_headers,
            )
            self.assertEqual(r_exec.status_code, status.HTTP_201_CREATED)
            self.assertEqual(r_exec.data["items"][0]["unit_price"], "75.00")
        expired_special.refresh_from_db()
        self.assertEqual(expired_special.price, Decimal("75.00"))
