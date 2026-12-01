from datetime import time, timedelta
from decimal import Decimal
import uuid

from django.apps import apps
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from .models import Cart, Order, OrderStatus


class OrdersModuleAPITests(APITestCase):
    """End-to-end API tests for cart, checkout, kitchen lifecycle, QR pickup, and no-show strikes."""

    def setUp(self):
        Tenant = apps.get_model("tenants", "Tenant")
        Canteen = apps.get_model("canteens", "Canteen")
        MenuCategory = apps.get_model("menu", "MenuCategory")
        MenuItem = apps.get_model("menu", "MenuItem")
        ItemOptionChoice = apps.get_model("menu", "ItemOptionChoice")
        OptionGroup = ItemOptionChoice._meta.get_field("group").related_model
        User = get_user_model()

        self.tenant = self._create_tenant(Tenant, "Campus A")
        self.other_tenant = self._create_tenant(Tenant, "Campus B")

        self.canteen_a = self._create_canteen(Canteen, self.tenant, "Main Canteen")
        self.canteen_b = self._create_canteen(Canteen, self.tenant, "North Cafe")

        self.student = self._create_user(
            User,
            email="student@campusa.edu",
            full_name="Aarav Student",
            role="STUDENT",
            tenant=self.tenant,
        )
        self.staff_a = self._create_user(
            User,
            email="staff@campusa.edu",
            full_name="Chef Staff",
            role="STAFF",
            tenant=self.tenant,
            canteen_id=self.canteen_a.id,
        )
        self.staff_b = self._create_user(
            User,
            email="staffb@campusa.edu",
            full_name="North Staff",
            role="STAFF",
            tenant=self.tenant,
            canteen_id=self.canteen_b.id,
        )

        self.cat_a = MenuCategory.objects.create(canteen=self.canteen_a, name="Breakfast")
        self.cat_b = MenuCategory.objects.create(canteen=self.canteen_b, name="Beverages")

        self.item_a1 = MenuItem.objects.create(
            canteen=self.canteen_a,
            category=self.cat_a,
            name="Masala Dosa",
            price=Decimal("60.00"),
            prep_time_minutes=10,
            is_available=True,
            daily_stock_limit=5,
            is_active=True,
        )
        self.item_b1 = MenuItem.objects.create(
            canteen=self.canteen_b,
            category=self.cat_b,
            name="Cold Coffee",
            price=Decimal("45.00"),
            prep_time_minutes=5,
            is_available=True,
            daily_stock_limit=10,
            is_active=True,
        )

        group_kwargs = {"name": "Add-ons"}
        for field in OptionGroup._meta.fields:
            if field.related_model == MenuItem:
                group_kwargs[field.name] = self.item_a1
                break
        if "tenant" in [f.name for f in OptionGroup._meta.fields] and "tenant" not in group_kwargs:
            group_kwargs["tenant"] = self.tenant
        self.option_group = OptionGroup.objects.create(**group_kwargs)

        self.choice_cheese = ItemOptionChoice.objects.create(
            group=self.option_group,
            label="Extra Cheese",
            extra_price=Decimal("15.00"),
            is_available=True,
        )

    @staticmethod
    def _create_tenant(Tenant, name):
        field_names = {f.name for f in Tenant._meta.fields}
        kwargs = {"name": name}
        if "slug" in field_names:
            kwargs["slug"] = f"{name.lower().replace(' ', '-')}-{uuid.uuid4().hex[:6]}"
        if "code" in field_names:
            kwargs["code"] = uuid.uuid4().hex[:8].upper()
        if "domain" in field_names:
            kwargs["domain"] = f"{uuid.uuid4().hex[:6]}.skiptray.local"
        if "is_active" in field_names:
            kwargs["is_active"] = True
        return Tenant.objects.create(**kwargs)

    @staticmethod
    def _create_canteen(Canteen, tenant, name):
        return Canteen.objects.create(
            tenant=tenant,
            name=name,
            is_open=True,
            opening_time=time(7, 0),
            closing_time=time(22, 0),
            prep_buffer_minutes=10,
            is_active=True,
        )

    @staticmethod
    def _create_user(User, *, email, full_name, role, tenant, canteen_id=None):
        user = User(
            email=email,
            full_name=full_name,
            role=role,
            tenant=tenant,
            canteen_id=canteen_id,
            is_active=True,
            strike_count=0,
            suspended_until=None,
        )
        if hasattr(user, "username") and not getattr(user, "username", None):
            user.username = email
        user.set_password("StrongPass123!")
        user.save()
        return user

    def _checkout_single_order(self, quantity=1, mark_paid=True):
        self.client.force_authenticate(user=self.student)
        add_resp = self.client.post(
            reverse("orders:cart-item-add"),
            {
                "menu_item_id": str(self.item_a1.id),
                "quantity": quantity,
                "choice_ids": [str(self.choice_cheese.id)],
            },
            format="json",
        )
        self.assertEqual(add_resp.status_code, status.HTTP_201_CREATED)

        checkout_resp = self.client.post(
            reverse("orders:checkout"),
            {"special_instructions": "Less oil"},
            format="json",
        )
        self.assertEqual(checkout_resp.status_code, status.HTTP_201_CREATED)
        order = Order.objects.get(id=checkout_resp.data["id"])
        if mark_paid:
            order.is_paid = True
            order.status = OrderStatus.PLACED
            order.save(update_fields=["is_paid", "status"])
        return order

    def test_single_canteen_cart_enforcement_and_clear(self):
        self.client.force_authenticate(user=self.student)

        resp1 = self.client.post(
            reverse("orders:cart-item-add"),
            {"menu_item_id": str(self.item_a1.id), "quantity": 1},
            format="json",
        )
        self.assertEqual(resp1.status_code, status.HTTP_201_CREATED)
        self.assertEqual(str(resp1.data["canteen"]), str(self.canteen_a.id))

        # Adding from a different canteen must fail
        resp2 = self.client.post(
            reverse("orders:cart-item-add"),
            {"menu_item_id": str(self.item_b1.id), "quantity": 1},
            format="json",
        )
        self.assertEqual(resp2.status_code, status.HTTP_400_BAD_REQUEST)

        # Clearing cart allows switching canteens
        del_resp = self.client.delete(reverse("orders:cart-detail"))
        self.assertEqual(del_resp.status_code, status.HTTP_204_NO_CONTENT)

        resp3 = self.client.post(
            reverse("orders:cart-item-add"),
            {"menu_item_id": str(self.item_b1.id), "quantity": 2},
            format="json",
        )
        self.assertEqual(resp3.status_code, status.HTTP_201_CREATED)
        self.assertEqual(str(resp3.data["canteen"]), str(self.canteen_b.id))

    def test_checkout_stock_decrement_and_snapshot(self):
        self.client.force_authenticate(user=self.student)
        pickup_slot = (timezone.now() + timedelta(minutes=30)).isoformat()

        add_resp = self.client.post(
            reverse("orders:cart-item-add"),
            {
                "menu_item_id": str(self.item_a1.id),
                "quantity": 2,
                "choice_ids": [str(self.choice_cheese.id)],
            },
            format="json",
        )
        self.assertEqual(add_resp.status_code, status.HTTP_201_CREATED)

        checkout_resp = self.client.post(
            reverse("orders:checkout"),
            {"pickup_slot": pickup_slot, "special_instructions": "Crispy"},
            format="json",
        )
        self.assertEqual(checkout_resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(checkout_resp.data["status"], OrderStatus.PENDING_PAYMENT)
        self.assertEqual(checkout_resp.data["total_amount"], "150.00")
        self.assertEqual(len(checkout_resp.data["items"]), 1)
        self.assertEqual(checkout_resp.data["items"][0]["item_name_snapshot"], "Masala Dosa")
        self.assertEqual(checkout_resp.data["items"][0]["unit_price_snapshot"], "75.00")

        self.item_a1.refresh_from_db()
        self.assertEqual(self.item_a1.daily_stock_limit, 3)

        cart = Cart.objects.get(user=self.student)
        self.assertIsNone(cart.canteen)
        self.assertEqual(cart.items.count(), 0)

        # Exceeding remaining stock (3) fails checkout
        self.client.post(
            reverse("orders:cart-item-add"),
            {"menu_item_id": str(self.item_a1.id), "quantity": 3},
            format="json",
        )
        self.item_a1.daily_stock_limit = 2
        self.item_a1.save(update_fields=["daily_stock_limit"])

        fail_checkout = self.client.post(reverse("orders:checkout"), {}, format="json")
        self.assertEqual(fail_checkout.status_code, status.HTTP_400_BAD_REQUEST)

    def test_kitchen_order_lifecycle_state_machine(self):
        order = self._checkout_single_order(quantity=1, mark_paid=True)
        status_url = reverse("orders:order-status-update", kwargs={"order_id": order.id})

        # Customer cannot advance order status
        self.client.force_authenticate(user=self.student)
        forbidden = self.client.patch(status_url, {"status": OrderStatus.ACCEPTED}, format="json")
        self.assertEqual(forbidden.status_code, status.HTTP_403_FORBIDDEN)

        # Staff from another canteen cannot advance order status
        self.client.force_authenticate(user=self.staff_b)
        wrong_canteen = self.client.patch(status_url, {"status": OrderStatus.ACCEPTED}, format="json")
        self.assertEqual(wrong_canteen.status_code, status.HTTP_403_FORBIDDEN)

        # Valid transitions: PLACED -> ACCEPTED -> PREPARING -> READY
        self.client.force_authenticate(user=self.staff_a)
        for next_status in [OrderStatus.ACCEPTED, OrderStatus.PREPARING, OrderStatus.READY]:
            res = self.client.patch(status_url, {"status": next_status}, format="json")
            self.assertEqual(res.status_code, status.HTTP_200_OK)
            self.assertEqual(res.data["status"], next_status)

        # Cannot cancel once PREPARING/READY
        invalid_cancel = self.client.patch(
            status_url, {"status": OrderStatus.CANCELLED}, format="json"
        )
        self.assertEqual(invalid_cancel.status_code, status.HTTP_400_BAD_REQUEST)

        # Separate order can be cancelled before PREPARING
        order2 = self._checkout_single_order(quantity=1, mark_paid=True)
        cancel_url = reverse("orders:order-status-update", kwargs={"order_id": order2.id})
        self.client.force_authenticate(user=self.staff_a)
        cancel_res = self.client.patch(
            cancel_url, {"status": OrderStatus.CANCELLED}, format="json"
        )
        self.assertEqual(cancel_res.status_code, status.HTTP_200_OK)
        self.assertEqual(cancel_res.data["status"], OrderStatus.CANCELLED)

    def test_qr_pickup_verification_and_replay_rejection(self):
        order = self._checkout_single_order(quantity=1, mark_paid=True)
        order.status = OrderStatus.READY
        order.save(update_fields=["status"])

        verify_url = reverse(
            "orders:verify-pickup", kwargs={"canteen_id": self.canteen_a.id}
        )
        self.client.force_authenticate(user=self.staff_a)

        # Invalid token rejected
        invalid_resp = self.client.post(
            verify_url, {"pickup_token": "invalidtoken123"}, format="json"
        )
        self.assertEqual(invalid_resp.status_code, status.HTTP_400_BAD_REQUEST)

        # Valid token completes order
        ok_resp = self.client.post(
            verify_url, {"pickup_token": order.pickup_token}, format="json"
        )
        self.assertEqual(ok_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(ok_resp.data["status"], OrderStatus.COMPLETED)

        # Replay of same token rejected
        replay_resp = self.client.post(
            verify_url, {"pickup_token": order.pickup_token}, format="json"
        )
        self.assertEqual(replay_resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_three_no_show_strikes_automatically_suspend_user(self):
        for expected_strike in (1, 2, 3):
            order = self._checkout_single_order(quantity=1, mark_paid=True)
            order.status = OrderStatus.READY
            order.save(update_fields=["status"])

            no_show_url = reverse("orders:order-no-show", kwargs={"order_id": order.id})
            self.client.force_authenticate(user=self.staff_a)
            resp = self.client.post(no_show_url, {}, format="json")
            self.assertEqual(resp.status_code, status.HTTP_200_OK)
            self.assertEqual(resp.data["status"], OrderStatus.NO_SHOW)

            self.student.refresh_from_db()
            self.assertEqual(self.student.strike_count, expected_strike)
            if expected_strike < 3:
                self.assertIsNone(self.student.suspended_until)
            else:
                self.assertIsNotNone(self.student.suspended_until)
                self.assertGreater(self.student.suspended_until, timezone.now())

        # Suspended student is blocked from adding items to cart
        self.client.force_authenticate(user=self.student)
        blocked_resp = self.client.post(
            reverse("orders:cart-item-add"),
            {"menu_item_id": str(self.item_a1.id), "quantity": 1},
            format="json",
        )
        self.assertEqual(blocked_resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_my_orders_canteen_queue_and_checkout_pickup_guards(self):
        Canteen = apps.get_model("canteens", "Canteen")
        MenuCategory = apps.get_model("menu", "MenuCategory")
        MenuItem = apps.get_model("menu", "MenuItem")

        other_canteen = self._create_canteen(Canteen, self.other_tenant, "Other Campus Cafe")
        other_cat = MenuCategory.objects.create(canteen=other_canteen, name="Snacks")
        other_item = MenuItem.objects.create(
            canteen=other_canteen,
            category=other_cat,
            name="Cross Tenant Samosa",
            price=Decimal("20.00"),
            prep_time_minutes=5,
            is_available=True,
            daily_stock_limit=10,
            is_active=True,
        )

        # Cross-tenant item add is rejected
        self.client.force_authenticate(user=self.student)
        cross_resp = self.client.post(
            reverse("orders:cart-item-add"),
            {"menu_item_id": str(other_item.id), "quantity": 1},
            format="json",
        )
        self.assertEqual(cross_resp.status_code, status.HTTP_400_BAD_REQUEST)

        # Closed canteen rejects checkout
        order = self._checkout_single_order(quantity=1, mark_paid=True)
        my_orders_resp = self.client.get(reverse("orders:my-orders"))
        self.assertEqual(my_orders_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(my_orders_resp.data), 1)
        self.assertEqual(my_orders_resp.data[0]["id"], str(order.id))

        # Canteen queue lists PLACED order for authorized staff only
        queue_url = reverse(
            "orders:canteen-order-queue", kwargs={"canteen_id": self.canteen_a.id}
        )
        self.client.force_authenticate(user=self.staff_b)
        self.assertEqual(self.client.get(queue_url).status_code, status.HTTP_403_FORBIDDEN)

        self.client.force_authenticate(user=self.staff_a)
        queue_resp = self.client.get(queue_url)
        self.assertEqual(queue_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(queue_resp.data), 1)

        # Unpaid READY order cannot be picked up via QR
        unpaid_order = self._checkout_single_order(quantity=1, mark_paid=False)
        unpaid_order.status = OrderStatus.READY
        unpaid_order.save(update_fields=["status"])
        verify_url = reverse(
            "orders:verify-pickup", kwargs={"canteen_id": self.canteen_a.id}
        )
        self.client.force_authenticate(user=self.staff_a)
        unpaid_resp = self.client.post(
            verify_url, {"pickup_token": unpaid_order.pickup_token}, format="json"
        )
        self.assertEqual(unpaid_resp.status_code, status.HTTP_400_BAD_REQUEST)

        # Closed canteen blocks checkout
        self.client.force_authenticate(user=self.student)
        self.client.post(
            reverse("orders:cart-item-add"),
            {"menu_item_id": str(self.item_a1.id), "quantity": 1},
            format="json",
        )
        self.canteen_a.is_open = False
        self.canteen_a.save(update_fields=["is_open"])
        closed_resp = self.client.post(reverse("orders:checkout"), {}, format="json")
        self.assertEqual(closed_resp.status_code, status.HTTP_400_BAD_REQUEST)

