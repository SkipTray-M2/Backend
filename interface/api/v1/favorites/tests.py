"""Unit and API integration tests for Favorites & Multi-Item Meal Presets (PRD 1B — Dev 2)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone as dt_timezone
from decimal import Decimal
import uuid

from django.db import connection
from django.test import SimpleTestCase, override_settings
import jwt
from rest_framework import status
from rest_framework.test import APITestCase

from application.favorites.manage_favorites import (
    CreateFavoriteUseCase,
    RemoveFavoriteUseCase,
)
from domain.common.exceptions import (
    ConflictDomainException,
    ForbiddenDomainException,
    NotFoundDomainException,
    ValidationDomainException,
)
from infrastructure.persistence.models import (
    PublicCanteen,
    PublicMenuItem,
    PublicProfile,
    PublicTenant,
    PublicTenantSettings,
    PublicUserFavorite,
)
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


class _TrackingUoW:
    def __init__(self) -> None:
        self.entered = 0
        self.exited = 0

    def __enter__(self) -> _TrackingUoW:
        self.entered += 1
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.exited += 1


class _InMemoryFavoriteRepo:
    def __init__(self, rows: dict[uuid.UUID, dict] | None = None) -> None:
        self.rows = dict(rows or {})

    def list_favorites(self, *, tenant_id: uuid.UUID, user_id: uuid.UUID) -> list[dict]:
        return [
            r for r in self.rows.values() if r["tenant_id"] == tenant_id and r["user_id"] == user_id
        ]

    def get_favorite_by_id(self, *, favorite_id: uuid.UUID, user_id: uuid.UUID) -> dict | None:
        row = self.rows.get(favorite_id)
        if row and row["user_id"] == user_id:
            return row
        return None

    def create_favorite(self, **kwargs) -> dict:
        fid = uuid.uuid4()
        row = {"id": fid, **kwargs}
        self.rows[fid] = row
        return row

    def delete_favorite(self, *, favorite_id: uuid.UUID, user_id: uuid.UUID) -> bool:
        row = self.rows.get(favorite_id)
        if row and row["user_id"] == user_id:
            del self.rows[favorite_id]
            return True
        return False


class _InMemoryCanteenRepo:
    def __init__(self, canteens: dict[uuid.UUID, dict]) -> None:
        self.canteens = canteens

    def get_canteen(self, canteen_id: uuid.UUID, *, tenant_id: uuid.UUID | None = None) -> dict | None:
        c = self.canteens.get(canteen_id)
        if c and tenant_id is not None and c["tenant_id"] != tenant_id:
            return None
        return c


class _InMemoryMenuRepo:
    def __init__(self, items: dict[uuid.UUID, dict]) -> None:
        self.items = items

    def get_menu_items_by_ids(self, item_ids: list[uuid.UUID], *, for_update: bool = False) -> list[dict]:
        return [self.items[mid] for mid in item_ids if mid in self.items]


class ManageFavoritesUnitTests(SimpleTestCase):
    def setUp(self) -> None:
        self.tenant_id = uuid.uuid4()
        self.other_tenant_id = uuid.uuid4()
        self.user_id = uuid.uuid4()
        self.canteen_id = uuid.uuid4()
        self.inactive_canteen_id = uuid.uuid4()
        self.other_canteen_id = uuid.uuid4()
        self.item_a = uuid.uuid4()
        self.item_b = uuid.uuid4()
        self.other_canteen_item = uuid.uuid4()

        self.uow = _TrackingUoW()
        self.fav_repo = _InMemoryFavoriteRepo()
        self.canteen_repo = _InMemoryCanteenRepo(
            {
                self.canteen_id: {"id": self.canteen_id, "tenant_id": self.tenant_id, "is_active": True},
                self.inactive_canteen_id: {
                    "id": self.inactive_canteen_id,
                    "tenant_id": self.tenant_id,
                    "is_active": False,
                },
                self.other_canteen_id: {
                    "id": self.other_canteen_id,
                    "tenant_id": self.other_tenant_id,
                    "is_active": True,
                },
            }
        )
        self.menu_repo = _InMemoryMenuRepo(
            {
                self.item_a: {"id": self.item_a, "tenant_id": self.tenant_id, "canteen_id": self.canteen_id},
                self.item_b: {"id": self.item_b, "tenant_id": self.tenant_id, "canteen_id": self.canteen_id},
                self.other_canteen_item: {
                    "id": self.other_canteen_item,
                    "tenant_id": self.other_tenant_id,
                    "canteen_id": self.other_canteen_id,
                },
            }
        )
        self.create_uc = CreateFavoriteUseCase(
            lambda: self.uow,
            self.fav_repo,
            self.canteen_repo,
            self.menu_repo,
        )
        self.remove_uc = RemoveFavoriteUseCase(lambda: self.uow, self.fav_repo)

    def test_create_item_and_preset_use_uow_and_validate_all_items(self) -> None:
        item_fav = self.create_uc.execute(
            tenant_id=self.tenant_id,
            user_id=self.user_id,
            favorite_type="ITEM",
            canteen_id=self.canteen_id,
            menu_item_id=self.item_a,
        )
        self.assertEqual(item_fav["favorite_type"], "ITEM")
        self.assertIsNone(item_fav["preset_name"])
        self.assertIsNone(item_fav["preset_items"])
        self.assertEqual(self.uow.entered, 1)

        with self.assertRaises(ConflictDomainException) as dup_ctx:
            self.create_uc.execute(
                tenant_id=self.tenant_id,
                user_id=self.user_id,
                favorite_type="ITEM",
                canteen_id=self.canteen_id,
                menu_item_id=self.item_a,
            )
        self.assertEqual(dup_ctx.exception.code, "FAVORITE_ALREADY_EXISTS")

        preset_fav = self.create_uc.execute(
            tenant_id=self.tenant_id,
            user_id=self.user_id,
            favorite_type="PRESET",
            canteen_id=self.canteen_id,
            preset_name="Combo Meal",
            preset_items=[
                {"menu_item_id": self.item_a, "quantity": 1},
                {"menu_item_id": self.item_b, "quantity": 2},
            ],
        )
        self.assertEqual(preset_fav["favorite_type"], "PRESET")
        self.assertIsNone(preset_fav["menu_item_id"])
        self.assertEqual(len(preset_fav["preset_items"]), 2)
        self.assertEqual(self.uow.entered, 3)

    def test_rejects_invalid_preset_items_and_cross_tenant_delete(self) -> None:
        with self.assertRaises(ValidationDomainException) as dup_preset_ctx:
            self.create_uc.execute(
                tenant_id=self.tenant_id,
                user_id=self.user_id,
                favorite_type="PRESET",
                canteen_id=self.canteen_id,
                preset_name="Dup Item Combo",
                preset_items=[
                    {"menu_item_id": self.item_a, "quantity": 1},
                    {"menu_item_id": self.item_a, "quantity": 2},
                ],
            )
        self.assertEqual(dup_preset_ctx.exception.code, "INVALID_PRESET_ITEMS")

        with self.assertRaises(ValidationDomainException) as missing_ctx:
            self.create_uc.execute(
                tenant_id=self.tenant_id,
                user_id=self.user_id,
                favorite_type="PRESET",
                canteen_id=self.canteen_id,
                preset_name="Bad Combo",
                preset_items=[{"menu_item_id": uuid.uuid4(), "quantity": 1}],
            )
        self.assertEqual(missing_ctx.exception.code, "INVALID_MENU_ITEM")

        with self.assertRaises(ValidationDomainException) as cross_ctx:
            self.create_uc.execute(
                tenant_id=self.tenant_id,
                user_id=self.user_id,
                favorite_type="PRESET",
                canteen_id=self.canteen_id,
                preset_name="Cross Canteen",
                preset_items=[{"menu_item_id": self.other_canteen_item, "quantity": 1}],
            )
        self.assertEqual(cross_ctx.exception.code, "INVALID_MENU_ITEM")

        with self.assertRaises(ValidationDomainException):
            self.create_uc.execute(
                tenant_id=self.tenant_id,
                user_id=self.user_id,
                favorite_type="PRESET",
                canteen_id=self.canteen_id,
                preset_name="Bool Qty",
                preset_items=[{"menu_item_id": self.item_a, "quantity": True}],
            )

        foreign_fav_id = uuid.uuid4()
        self.fav_repo.rows[foreign_fav_id] = {
            "id": foreign_fav_id,
            "tenant_id": self.other_tenant_id,
            "user_id": self.user_id,
            "favorite_type": "ITEM",
            "canteen_id": self.other_canteen_id,
            "menu_item_id": self.other_canteen_item,
            "preset_name": None,
            "preset_items": None,
        }
        with self.assertRaises(ForbiddenDomainException):
            self.remove_uc.execute(
                tenant_id=self.tenant_id,
                user_id=self.user_id,
                favorite_id=foreign_fav_id,
            )

        with self.assertRaises(NotFoundDomainException):
            self.remove_uc.execute(
                tenant_id=self.tenant_id,
                user_id=self.user_id,
                favorite_id=uuid.uuid4(),
            )


@override_settings(
    SUPABASE_JWT_SECRET=TEST_JWT_SECRET,
    SUPABASE_URL="",
    SECURE_SSL_REDIRECT=False,
)
class FavoritesAPITests(APITestCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        is_postgres = connection.vendor == "postgresql"
        with connection.cursor() as cursor:
            for stmt in _build_ddl_statements(is_postgres):
                cursor.execute(stmt)
            cursor.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS uq_user_favorites_single_item
                  ON user_favorites (user_id, menu_item_id)
                  WHERE favorite_type = 'ITEM'
                """
            )

    def setUp(self) -> None:
        self.tenant_id = uuid.uuid4()
        self.other_tenant_id = uuid.uuid4()
        self.canteen_id = uuid.uuid4()
        self.same_tenant_other_canteen_id = uuid.uuid4()
        self.inactive_canteen_id = uuid.uuid4()
        self.other_tenant_canteen_id = uuid.uuid4()
        self.student_id = uuid.uuid4()
        self.other_student_id = uuid.uuid4()
        self.other_tenant_student_id = uuid.uuid4()
        self.admin_id = uuid.uuid4()

        self.tenant = PublicTenant.objects.create(
            id=self.tenant_id,
            name="Alpha University",
            slug="alpha-uni",
            is_active=True,
        )
        self.other_tenant = PublicTenant.objects.create(
            id=self.other_tenant_id,
            name="Beta University",
            slug="beta-uni",
            is_active=True,
        )
        PublicTenantSettings.objects.create(
            id=uuid.uuid4(),
            tenant=self.tenant,
            display_name="Alpha Eats",
        )
        PublicTenantSettings.objects.create(
            id=uuid.uuid4(),
            tenant=self.other_tenant,
            display_name="Beta Eats",
        )

        PublicCanteen.objects.create(
            id=self.canteen_id,
            tenant_id=self.tenant_id,
            name="North Canteen",
            is_active=True,
        )
        PublicCanteen.objects.create(
            id=self.same_tenant_other_canteen_id,
            tenant_id=self.tenant_id,
            name="South Canteen",
            is_active=True,
        )
        PublicCanteen.objects.create(
            id=self.inactive_canteen_id,
            tenant_id=self.tenant_id,
            name="Closed Canteen",
            is_active=False,
        )
        PublicCanteen.objects.create(
            id=self.other_tenant_canteen_id,
            tenant_id=self.other_tenant_id,
            name="Beta Canteen",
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
        PublicProfile.objects.create(
            id=self.admin_id,
            name="Canteen Admin",
            role="CANTEEN_ADMIN",
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            must_change_password=False,
        )

        self.item1 = PublicMenuItem.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            name="Masala Dosa",
            price=Decimal("55.00"),
            veg_non_veg="VEG",
            category="Breakfast",
        )
        self.item2 = PublicMenuItem.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            name="Filter Coffee",
            price=Decimal("20.00"),
            veg_non_veg="VEG",
            category="Beverages",
        )
        self.other_canteen_item = PublicMenuItem.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.same_tenant_other_canteen_id,
            name="Veg Pulao",
            price=Decimal("70.00"),
            veg_non_veg="VEG",
            category="Meals",
        )
        self.inactive_canteen_item = PublicMenuItem.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.inactive_canteen_id,
            name="Old Sandwich",
            price=Decimal("40.00"),
            veg_non_veg="VEG",
            category="Snacks",
        )
        self.other_tenant_item = PublicMenuItem.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.other_tenant_id,
            canteen_id=self.other_tenant_canteen_id,
            name="Beta Burger",
            price=Decimal("90.00"),
            veg_non_veg="VEG",
            category="Snacks",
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
            "HTTP_AUTHORIZATION": f"Bearer {_make_jwt(self.other_tenant_student_id, 'beta@beta.edu')}",
            "HTTP_X_TENANT_SLUG": "beta-uni",
        }
        self.admin_headers = {
            "HTTP_AUTHORIZATION": f"Bearer {_make_jwt(self.admin_id, 'admin@alpha.edu')}",
            "HTTP_X_TENANT_SLUG": "alpha-uni",
        }

    def tearDown(self) -> None:
        for model in (
            PublicUserFavorite,
            PublicMenuItem,
            PublicCanteen,
            PublicProfile,
            PublicTenantSettings,
            PublicTenant,
        ):
            model.objects.all().delete()

    def test_create_retrieve_and_delete_item_and_preset_favorites(self) -> None:
        # 1. Create ITEM favorite
        r_item = self.client.post(
            "/api/v1/favorites/",
            {
                "favorite_type": "ITEM",
                "canteen_id": str(self.canteen_id),
                "menu_item_id": str(self.item1.id),
            },
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r_item.status_code, status.HTTP_201_CREATED)
        self.assertEqual(r_item.data["favorite_type"], "ITEM")
        self.assertEqual(str(r_item.data["menu_item_id"]), str(self.item1.id))
        item_fav_id = r_item.data["id"]

        # Duplicate ITEM favorite -> 409 FAVORITE_ALREADY_EXISTS
        r_dup = self.client.post(
            "/api/v1/favorites/",
            {
                "favorite_type": "ITEM",
                "canteen_id": str(self.canteen_id),
                "menu_item_id": str(self.item1.id),
            },
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r_dup.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(r_dup.data["code"], "FAVORITE_ALREADY_EXISTS")

        # 2. Create multi-item PRESET favorite
        r_preset = self.client.post(
            "/api/v1/favorites/",
            {
                "favorite_type": "PRESET",
                "canteen_id": str(self.canteen_id),
                "preset_name": "Breakfast Combo",
                "preset_items": [
                    {"menu_item_id": str(self.item1.id), "quantity": 1},
                    {"menu_item_id": str(self.item2.id), "quantity": 2},
                ],
            },
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r_preset.status_code, status.HTTP_201_CREATED)
        self.assertEqual(r_preset.data["favorite_type"], "PRESET")
        self.assertEqual(r_preset.data["preset_name"], "Breakfast Combo")
        self.assertEqual(len(r_preset.data["preset_items"]), 2)
        preset_fav_id = r_preset.data["id"]

        # 3. Retrieve favorites (only authenticated user's favorites)
        r_list = self.client.get("/api/v1/favorites/", **self.student_headers)
        self.assertEqual(r_list.status_code, status.HTTP_200_OK)
        self.assertEqual(len(r_list.data["results"]), 2)

        r_other_list = self.client.get("/api/v1/favorites/", **self.other_student_headers)
        self.assertEqual(r_other_list.status_code, status.HTTP_200_OK)
        self.assertEqual(len(r_other_list.data["results"]), 0)

        # 4. Delete ITEM via query param ?id= and verify re-creating succeeds
        r_del_item = self.client.delete(
            f"/api/v1/favorites/?id={item_fav_id}",
            **self.student_headers,
        )
        self.assertEqual(r_del_item.status_code, status.HTTP_204_NO_CONTENT)

        r_readd = self.client.post(
            "/api/v1/favorites/",
            {
                "favorite_type": "ITEM",
                "canteen_id": str(self.canteen_id),
                "menu_item_id": str(self.item1.id),
            },
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r_readd.status_code, status.HTTP_201_CREATED)

        # Delete PRESET via JSON body {"id": ...}
        r_del_preset = self.client.delete(
            "/api/v1/favorites/",
            {"id": str(preset_fav_id)},
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r_del_preset.status_code, status.HTTP_204_NO_CONTENT)

        # Delete remaining favorite via /api/v1/favorites/{favorite_id}
        r_del_detail = self.client.delete(
            f"/api/v1/favorites/{r_readd.data['id']}",
            **self.student_headers,
        )
        self.assertEqual(r_del_detail.status_code, status.HTTP_204_NO_CONTENT)

    def test_validation_errors_invalid_inactive_and_missing_fields(self) -> None:
        # Invalid favorite_type
        r_bad_type = self.client.post(
            "/api/v1/favorites/",
            {"favorite_type": "COMBO", "canteen_id": str(self.canteen_id)},
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r_bad_type.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(r_bad_type.data["code"], "VALIDATION_ERROR")

        # ITEM missing menu_item_id
        r_no_item = self.client.post(
            "/api/v1/favorites/",
            {"favorite_type": "ITEM", "canteen_id": str(self.canteen_id)},
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r_no_item.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(r_no_item.data["code"], "MISSING_MENU_ITEM")

        # ITEM with preset_items
        r_item_with_preset = self.client.post(
            "/api/v1/favorites/",
            {
                "favorite_type": "ITEM",
                "canteen_id": str(self.canteen_id),
                "menu_item_id": str(self.item1.id),
                "preset_items": [{"menu_item_id": str(self.item1.id), "quantity": 1}],
            },
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r_item_with_preset.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(r_item_with_preset.data["code"], "INVALID_FAVORITE_FIELDS")

        # PRESET missing preset_name
        r_no_name = self.client.post(
            "/api/v1/favorites/",
            {
                "favorite_type": "PRESET",
                "canteen_id": str(self.canteen_id),
                "preset_items": [{"menu_item_id": str(self.item1.id), "quantity": 1}],
            },
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r_no_name.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(r_no_name.data["code"], "INVALID_PRESET_NAME")

        # PRESET empty preset_items
        r_empty_items = self.client.post(
            "/api/v1/favorites/",
            {
                "favorite_type": "PRESET",
                "canteen_id": str(self.canteen_id),
                "preset_name": "Empty",
                "preset_items": [],
            },
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r_empty_items.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(r_empty_items.data["code"], "EMPTY_PRESET_ITEMS")

        # PRESET with menu_item_id
        r_preset_with_item = self.client.post(
            "/api/v1/favorites/",
            {
                "favorite_type": "PRESET",
                "canteen_id": str(self.canteen_id),
                "menu_item_id": str(self.item1.id),
                "preset_name": "Conflict",
                "preset_items": [{"menu_item_id": str(self.item1.id), "quantity": 1}],
            },
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r_preset_with_item.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(r_preset_with_item.data["code"], "INVALID_FAVORITE_FIELDS")

        # Duplicate menu_item_id inside PRESET
        r_dup_preset_item = self.client.post(
            "/api/v1/favorites/",
            {
                "favorite_type": "PRESET",
                "canteen_id": str(self.canteen_id),
                "preset_name": "Duplicate Item",
                "preset_items": [
                    {"menu_item_id": str(self.item1.id), "quantity": 1},
                    {"menu_item_id": str(self.item1.id), "quantity": 2},
                ],
            },
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r_dup_preset_item.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(r_dup_preset_item.data["code"], "INVALID_PRESET_ITEMS")

        # Nonexistent menu_item_id in ITEM
        r_missing_item = self.client.post(
            "/api/v1/favorites/",
            {
                "favorite_type": "ITEM",
                "canteen_id": str(self.canteen_id),
                "menu_item_id": str(uuid.uuid4()),
            },
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r_missing_item.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(r_missing_item.data["code"], "INVALID_MENU_ITEM")

        # Nonexistent menu_item_id in PRESET
        r_missing_preset_item = self.client.post(
            "/api/v1/favorites/",
            {
                "favorite_type": "PRESET",
                "canteen_id": str(self.canteen_id),
                "preset_name": "Bad Item",
                "preset_items": [
                    {"menu_item_id": str(self.item1.id), "quantity": 1},
                    {"menu_item_id": str(uuid.uuid4()), "quantity": 1},
                ],
            },
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r_missing_preset_item.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(r_missing_preset_item.data["code"], "INVALID_MENU_ITEM")

        # Item belonging to another canteen in PRESET
        r_wrong_canteen_item = self.client.post(
            "/api/v1/favorites/",
            {
                "favorite_type": "PRESET",
                "canteen_id": str(self.canteen_id),
                "preset_name": "Mixed Canteen",
                "preset_items": [
                    {"menu_item_id": str(self.item1.id), "quantity": 1},
                    {"menu_item_id": str(self.other_canteen_item.id), "quantity": 1},
                ],
            },
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r_wrong_canteen_item.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(r_wrong_canteen_item.data["code"], "INVALID_MENU_ITEM")

        # Inactive canteen
        r_inactive_canteen = self.client.post(
            "/api/v1/favorites/",
            {
                "favorite_type": "ITEM",
                "canteen_id": str(self.inactive_canteen_id),
                "menu_item_id": str(self.inactive_canteen_item.id),
            },
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r_inactive_canteen.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(r_inactive_canteen.data["code"], "INVALID_CANTEEN")

        # Invalid delete ID
        r_bad_del = self.client.delete("/api/v1/favorites/", **self.student_headers)
        self.assertEqual(r_bad_del.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(r_bad_del.data["code"], "INVALID_UUID")

    def test_cross_tenant_and_role_access_controls(self) -> None:
        # Cross-tenant canteen reference
        r_cross_canteen = self.client.post(
            "/api/v1/favorites/",
            {
                "favorite_type": "ITEM",
                "canteen_id": str(self.other_tenant_canteen_id),
                "menu_item_id": str(self.other_tenant_item.id),
            },
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r_cross_canteen.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(r_cross_canteen.data["code"], "INVALID_CANTEEN")

        # Cross-tenant header mismatch
        r_header_mismatch = self.client.get(
            "/api/v1/favorites/",
            HTTP_AUTHORIZATION=self.student_headers["HTTP_AUTHORIZATION"],
            HTTP_X_TENANT_SLUG="beta-uni",
        )
        self.assertEqual(r_header_mismatch.status_code, status.HTTP_403_FORBIDDEN)

        # Non-consumer role (CANTEEN_ADMIN) rejected
        r_admin = self.client.get("/api/v1/favorites/", **self.admin_headers)
        self.assertEqual(r_admin.status_code, status.HTTP_403_FORBIDDEN)

        # Cross-tenant / cross-user delete rejected
        r_other_create = self.client.post(
            "/api/v1/favorites/",
            {
                "favorite_type": "ITEM",
                "canteen_id": str(self.other_tenant_canteen_id),
                "menu_item_id": str(self.other_tenant_item.id),
            },
            format="json",
            **self.other_tenant_headers,
        )
        self.assertEqual(r_other_create.status_code, status.HTTP_201_CREATED)
        other_fav_id = r_other_create.data["id"]

        r_cross_del = self.client.delete(
            f"/api/v1/favorites/?id={other_fav_id}",
            **self.student_headers,
        )
        self.assertEqual(r_cross_del.status_code, status.HTTP_404_NOT_FOUND)
