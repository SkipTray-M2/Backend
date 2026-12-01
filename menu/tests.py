from datetime import time
from decimal import Decimal

from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.test import APITestCase

from canteens.models import Canteen  # pyright: ignore[reportMissingImports]
from menu.models import (
    FoodType,
    ItemOptionChoice,
    ItemOptionGroup,
    MenuCategory,
    MenuItem,
)
from tenants.models import Tenant  # pyright: ignore[reportMissingImports]

User = get_user_model()


class MenuModuleAPITests(APITestCase):
    def setUp(self):
        self.tenant_a = Tenant.objects.create(name="Alpha University", slug="alpha-uni")
        self.tenant_b = Tenant.objects.create(name="Beta University", slug="beta-uni")

        self.canteen_a1 = Canteen.objects.create(
            tenant=self.tenant_a,
            name="Central Canteen",
            location_block="Block A",
            opening_time=time(8, 0),
            closing_time=time(22, 0),
        )
        self.canteen_a2 = Canteen.objects.create(
            tenant=self.tenant_a,
            name="Night Canteen",
            location_block="Hostel 2",
            opening_time=time(8, 0),
            closing_time=time(22, 0),
        )
        self.canteen_b1 = Canteen.objects.create(
            tenant=self.tenant_b,
            name="Beta Main Canteen",
            location_block="Science Block",
            opening_time=time(8, 0),
            closing_time=time(22, 0),
        )

        self.uni_admin_a = User.objects.create_user(
            email="uniadmin@alpha.edu",
            password="password123",
            full_name="Alpha Uni Admin",
            role="UNI_ADMIN",
            tenant=self.tenant_a,
        )
        self.uni_admin_b = User.objects.create_user(
            email="uniadmin@beta.edu",
            password="password123",
            full_name="Beta Uni Admin",
            role="UNI_ADMIN",
            tenant=self.tenant_b,
        )
        self.canteen_admin_a1 = User.objects.create_user(
            email="cadmin1@alpha.edu",
            password="password123",
            full_name="Canteen A1 Admin",
            role="CANTEEN_ADMIN",
            tenant=self.tenant_a,
            canteen_id=self.canteen_a1.id,
        )
        self.canteen_admin_a2 = User.objects.create_user(
            email="cadmin2@alpha.edu",
            password="password123",
            full_name="Canteen A2 Admin",
            role="CANTEEN_ADMIN",
            tenant=self.tenant_a,
            canteen_id=self.canteen_a2.id,
        )
        self.staff_a1 = User.objects.create_user(
            email="staff1@alpha.edu",
            password="password123",
            full_name="Staff A1",
            role="STAFF",
            tenant=self.tenant_a,
            canteen_id=self.canteen_a1.id,
        )
        self.staff_a2 = User.objects.create_user(
            email="staff2@alpha.edu",
            password="password123",
            full_name="Staff A2",
            role="STAFF",
            tenant=self.tenant_a,
            canteen_id=self.canteen_a2.id,
        )
        self.student_a = User.objects.create_user(
            email="student@alpha.edu",
            password="password123",
            full_name="Alpha Student",
            role="STUDENT",
            tenant=self.tenant_a,
        )
        self.student_b = User.objects.create_user(
            email="student@beta.edu",
            password="password123",
            full_name="Beta Student",
            role="STUDENT",
            tenant=self.tenant_b,
        )

        self.cat_a1_breakfast = MenuCategory.objects.create(
            canteen=self.canteen_a1,
            name="Breakfast",
            display_order=1,
        )
        self.cat_a1_beverages = MenuCategory.objects.create(
            canteen=self.canteen_a1,
            name="Beverages",
            display_order=2,
        )
        self.cat_a2_snacks = MenuCategory.objects.create(
            canteen=self.canteen_a2,
            name="Snacks",
            display_order=1,
        )

        self.item_dosa = MenuItem.objects.create(
            canteen=self.canteen_a1,
            category=self.cat_a1_breakfast,
            name="Masala Dosa",
            description="Crispy South Indian dosa with potato masala",
            price=Decimal("60.00"),
            food_type=FoodType.VEG,
            prep_time_minutes=12,
            is_available=True,
        )
        self.item_omelette = MenuItem.objects.create(
            canteen=self.canteen_a1,
            category=self.cat_a1_breakfast,
            name="Cheese Omelette",
            description="Two-egg omelette with cheddar",
            price=Decimal("55.00"),
            food_type=FoodType.EGG,
            prep_time_minutes=8,
            is_available=False,
        )
        self.item_chicken_roll = MenuItem.objects.create(
            canteen=self.canteen_a1,
            category=self.cat_a1_beverages,
            name="Chicken Tikka Wrap",
            description="Spiced grilled chicken wrap",
            price=Decimal("110.00"),
            food_type=FoodType.NON_VEG,
            prep_time_minutes=15,
            is_available=True,
        )

    def _headers(self, tenant=None):
        active_tenant = tenant or self.tenant_a
        return {"HTTP_X_TENANT_SLUG": active_tenant.slug}

    def test_category_crud_and_duplicate_rejection(self):
        create_url = f"/api/menu/canteen/{self.canteen_a1.id}/categories/"

        # Student cannot create a category
        self.client.force_authenticate(user=self.student_a)
        resp_forbidden = self.client.post(
            create_url,
            {"name": "Desserts", "display_order": 3},
            format="json",
            **self._headers(),
        )
        self.assertEqual(resp_forbidden.status_code, status.HTTP_403_FORBIDDEN)

        # Assigned CANTEEN_ADMIN can create a category
        self.client.force_authenticate(user=self.canteen_admin_a1)
        resp_create = self.client.post(
            create_url,
            {"name": "Desserts", "display_order": 3},
            format="json",
            **self._headers(),
        )
        self.assertEqual(resp_create.status_code, status.HTTP_201_CREATED)
        category_id = resp_create.data["id"]
        self.assertEqual(resp_create.data["name"], "Desserts")

        # Duplicate category name in same canteen rejected (case-insensitive)
        resp_dup = self.client.post(
            create_url,
            {"name": "desserts", "display_order": 4},
            format="json",
            **self._headers(),
        )
        self.assertEqual(resp_dup.status_code, status.HTTP_400_BAD_REQUEST)

        # UNI_ADMIN of same tenant can update the category
        self.client.force_authenticate(user=self.uni_admin_a)
        update_url = f"/api/menu/categories/{category_id}/"
        resp_update = self.client.patch(
            update_url,
            {"name": "Sweet Treats", "display_order": 5},
            format="json",
            **self._headers(),
        )
        self.assertEqual(resp_update.status_code, status.HTTP_200_OK)
        self.assertEqual(resp_update.data["name"], "Sweet Treats")
        self.assertEqual(resp_update.data["display_order"], 5)

    def test_item_crud_and_validation_invariants(self):
        create_url = f"/api/menu/canteen/{self.canteen_a1.id}/items/"
        self.client.force_authenticate(user=self.canteen_admin_a1)

        # Price <= 0 rejected
        resp_bad_price = self.client.post(
            create_url,
            {
                "category_id": str(self.cat_a1_beverages.id),
                "name": "Cold Coffee",
                "price": "0.00",
            },
            format="json",
            **self._headers(),
        )
        self.assertEqual(resp_bad_price.status_code, status.HTTP_400_BAD_REQUEST)

        # prep_time_minutes < 1 rejected
        resp_bad_prep = self.client.post(
            create_url,
            {
                "category_id": str(self.cat_a1_beverages.id),
                "name": "Cold Coffee",
                "price": "50.00",
                "prep_time_minutes": 0,
            },
            format="json",
            **self._headers(),
        )
        self.assertEqual(resp_bad_prep.status_code, status.HTTP_400_BAD_REQUEST)

        # Valid item creation
        resp_create = self.client.post(
            create_url,
            {
                "category_id": str(self.cat_a1_beverages.id),
                "name": "Cold Coffee",
                "description": "Iced blended coffee",
                "price": "65.00",
                "food_type": FoodType.VEG,
                "prep_time_minutes": 5,
                "daily_stock_limit": 40,
            },
            format="json",
            **self._headers(),
        )
        self.assertEqual(resp_create.status_code, status.HTTP_201_CREATED)
        item_id = resp_create.data["id"]

        # Update item price and description
        resp_patch = self.client.patch(
            f"/api/menu/items/{item_id}/",
            {"price": "70.00", "daily_stock_limit": 50},
            format="json",
            **self._headers(),
        )
        self.assertEqual(resp_patch.status_code, status.HTTP_200_OK)
        self.assertEqual(Decimal(str(resp_patch.data["price"])), Decimal("70.00"))
        self.assertEqual(resp_patch.data["daily_stock_limit"], 50)

    def test_cross_canteen_category_id_rejected(self):
        self.client.force_authenticate(user=self.canteen_admin_a1)

        # Creating item in canteen_a1 with category belonging to canteen_a2
        resp_create = self.client.post(
            f"/api/menu/canteen/{self.canteen_a1.id}/items/",
            {
                "category_id": str(self.cat_a2_snacks.id),
                "name": "Samosa",
                "price": "20.00",
            },
            format="json",
            **self._headers(),
        )
        self.assertEqual(resp_create.status_code, status.HTTP_400_BAD_REQUEST)

        # Updating existing item in canteen_a1 to category from canteen_a2
        resp_update = self.client.patch(
            f"/api/menu/items/{self.item_dosa.id}/",
            {"category_id": str(self.cat_a2_snacks.id)},
            format="json",
            **self._headers(),
        )
        self.assertEqual(resp_update.status_code, status.HTTP_400_BAD_REQUEST)

    def test_staff_stock_toggles_and_manager_restrictions(self):
        # Assigned STAFF cannot create items
        self.client.force_authenticate(user=self.staff_a1)
        resp_create = self.client.post(
            f"/api/menu/canteen/{self.canteen_a1.id}/items/",
            {
                "category_id": str(self.cat_a1_breakfast.id),
                "name": "Idli",
                "price": "30.00",
            },
            format="json",
            **self._headers(),
        )
        self.assertEqual(resp_create.status_code, status.HTTP_403_FORBIDDEN)

        # Assigned STAFF can toggle item availability & set daily_stock_limit
        resp_toggle = self.client.patch(
            f"/api/menu/items/{self.item_dosa.id}/availability/",
            {"is_available": False, "daily_stock_limit": 0},
            format="json",
            **self._headers(),
        )
        self.assertEqual(resp_toggle.status_code, status.HTTP_200_OK)
        self.item_dosa.refresh_from_db()
        self.assertFalse(self.item_dosa.is_available)
        self.assertEqual(self.item_dosa.daily_stock_limit, 0)

        # Assigned STAFF can bulk update category availability
        resp_bulk = self.client.patch(
            f"/api/menu/categories/{self.cat_a1_breakfast.id}/availability/",
            {"is_available": True},
            format="json",
            **self._headers(),
        )
        self.assertEqual(resp_bulk.status_code, status.HTTP_200_OK)
        self.assertEqual(resp_bulk.data["updated_items_count"], 2)
        self.item_dosa.refresh_from_db()
        self.item_omelette.refresh_from_db()
        self.assertTrue(self.item_dosa.is_available)
        self.assertTrue(self.item_omelette.is_available)

        # STAFF from different canteen cannot toggle item availability
        self.client.force_authenticate(user=self.staff_a2)
        resp_wrong_staff = self.client.patch(
            f"/api/menu/items/{self.item_dosa.id}/availability/",
            {"is_available": False},
            format="json",
            **self._headers(),
        )
        self.assertEqual(resp_wrong_staff.status_code, status.HTTP_403_FORBIDDEN)

    def test_configure_item_option_group_with_choices(self):
        url = f"/api/menu/items/{self.item_dosa.id}/options/"

        # STAFF cannot configure option groups
        self.client.force_authenticate(user=self.staff_a1)
        resp_staff = self.client.post(
            url,
            {"name": "Add-ons", "choices": [{"label": "Extra Butter", "extra_price": "15.00"}]},
            format="json",
            **self._headers(),
        )
        self.assertEqual(resp_staff.status_code, status.HTTP_403_FORBIDDEN)

        # Negative extra_price rejected cleanly (atomic rollback)
        self.client.force_authenticate(user=self.canteen_admin_a1)
        resp_neg = self.client.post(
            url,
            {
                "name": "Spice Level",
                "is_required": True,
                "max_selections": 1,
                "choices": [{"label": "Mild", "extra_price": "-5.00"}],
            },
            format="json",
            **self._headers(),
        )
        self.assertEqual(resp_neg.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(ItemOptionGroup.objects.filter(item=self.item_dosa).count(), 0)

        # Valid nested option group & choices created
        resp_ok = self.client.post(
            url,
            {
                "name": "Add-ons",
                "is_required": False,
                "max_selections": 2,
                "choices": [
                    {"label": "Extra Ghee", "extra_price": "20.00", "is_available": True},
                    {"label": "Extra Chutney", "extra_price": "10.00", "is_available": True},
                ],
            },
            format="json",
            **self._headers(),
        )
        self.assertEqual(resp_ok.status_code, status.HTTP_201_CREATED)
        self.assertEqual(resp_ok.data["name"], "Add-ons")
        self.assertEqual(len(resp_ok.data["choices"]), 2)
        self.assertEqual(ItemOptionGroup.objects.filter(item=self.item_dosa).count(), 1)
        self.assertEqual(ItemOptionChoice.objects.filter(group__item=self.item_dosa).count(), 2)

    def test_student_catalog_filtering_and_nested_structure(self):
        # Add option group to Masala Dosa
        group = ItemOptionGroup.objects.create(
            item=self.item_dosa,
            name="Serving Style",
            is_required=True,
            max_selections=1,
        )
        ItemOptionChoice.objects.create(group=group, label="Paper Roast", extra_price=Decimal("10.00"))

        # Inactive item and inactive category must be excluded
        MenuItem.objects.create(
            canteen=self.canteen_a1,
            category=self.cat_a1_breakfast,
            name="Archived Poha",
            price=Decimal("35.00"),
            is_active=False,
        )
        MenuCategory.objects.create(
            canteen=self.canteen_a1,
            name="Archived Category",
            is_active=False,
        )

        self.client.force_authenticate(user=self.student_a)
        base_url = f"/api/menu/canteen/{self.canteen_a1.id}/catalog/"

        # Missing tenant header -> 400
        resp_no_tenant = self.client.get(base_url)
        self.assertEqual(resp_no_tenant.status_code, status.HTTP_400_BAD_REQUEST)

        # Unfiltered catalog returns active categories, active items, and nested options
        resp_all = self.client.get(base_url, **self._headers())
        self.assertEqual(resp_all.status_code, status.HTTP_200_OK)
        self.assertEqual(len(resp_all.data["categories"]), 2)
        breakfast_cat = resp_all.data["categories"][0]
        self.assertEqual(breakfast_cat["name"], "Breakfast")
        self.assertEqual(len(breakfast_cat["items"]), 2)
        dosa_payload = next(i for i in breakfast_cat["items"] if i["name"] == "Masala Dosa")
        self.assertEqual(len(dosa_payload["option_groups"]), 1)
        self.assertEqual(dosa_payload["option_groups"][0]["choices"][0]["label"], "Paper Roast")

        # Filter by available_only=true & food_type=VEG
        resp_veg_avail = self.client.get(
            f"{base_url}?food_type=VEG&available_only=true",
            **self._headers(),
        )
        self.assertEqual(resp_veg_avail.status_code, status.HTTP_200_OK)
        self.assertEqual(len(resp_veg_avail.data["categories"]), 1)
        self.assertEqual(len(resp_veg_avail.data["categories"][0]["items"]), 1)
        self.assertEqual(resp_veg_avail.data["categories"][0]["items"][0]["name"], "Masala Dosa")

        # Filter by search=chicken
        resp_search = self.client.get(f"{base_url}?search=chicken", **self._headers())
        self.assertEqual(resp_search.status_code, status.HTTP_200_OK)
        self.assertEqual(len(resp_search.data["categories"]), 1)
        self.assertEqual(resp_search.data["categories"][0]["items"][0]["name"], "Chicken Tikka Wrap")

    def test_cross_tenant_isolation(self):
        # Beta student requesting Alpha canteen with Beta tenant header -> 404
        self.client.force_authenticate(user=self.student_b)
        resp_wrong_tenant_canteen = self.client.get(
            f"/api/menu/canteen/{self.canteen_a1.id}/catalog/",
            **self._headers(self.tenant_b),
        )
        self.assertEqual(resp_wrong_tenant_canteen.status_code, status.HTTP_404_NOT_FOUND)

        # Beta student spoofing Alpha tenant header -> 403
        resp_spoof_header = self.client.get(
            f"/api/menu/canteen/{self.canteen_a1.id}/catalog/",
            **self._headers(self.tenant_a),
        )
        self.assertEqual(resp_spoof_header.status_code, status.HTTP_403_FORBIDDEN)

        # Beta UNI_ADMIN attempting to create category in Alpha canteen -> 403
        self.client.force_authenticate(user=self.uni_admin_b)
        resp_cross_mutate = self.client.post(
            f"/api/menu/canteen/{self.canteen_a1.id}/categories/",
            {"name": "Hack Category"},
            format="json",
            **self._headers(self.tenant_b),
        )
        self.assertEqual(resp_cross_mutate.status_code, status.HTTP_403_FORBIDDEN)

        # Wrong canteen admin in same tenant cannot mutate canteen_a1 -> 403
        self.client.force_authenticate(user=self.canteen_admin_a2)
        resp_wrong_canteen = self.client.post(
            f"/api/menu/canteen/{self.canteen_a1.id}/categories/",
            {"name": "Unauthorized Category"},
            format="json",
            **self._headers(self.tenant_a),
        )
        self.assertEqual(resp_wrong_canteen.status_code, status.HTTP_403_FORBIDDEN)
