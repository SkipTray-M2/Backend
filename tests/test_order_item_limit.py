from __future__ import annotations

from decimal import Decimal
from unittest.mock import MagicMock, Mock
from uuid import uuid4

from django.test import SimpleTestCase

from application.orders.consumer_use_cases import (
    OrderItemInput,
    PlaceOrderCommand,
    PlaceOrderUseCase,
)
from application.payments.use_cases import (
    CreatePaymentIntentCommand,
    CreatePaymentIntentUseCase,
    PaymentIntentItemInput,
)
from domain.canteens.entities import MenuItemEntity
from domain.canteens.scheduling import LunchSlotConfigEntity
from domain.common.exceptions import NotFoundDomainException, ValidationDomainException
from domain.orders.policies import (
    DEFAULT_MAX_ORDER_ITEMS,
    MaxOrderItemsExceeded,
    ensure_max_order_items,
    resolve_max_items_per_order,
)


def _payment_command(items: list[PaymentIntentItemInput]) -> CreatePaymentIntentCommand:
    return CreatePaymentIntentCommand(
        tenant_id=uuid4(),
        user_id=uuid4(),
        canteen_id=uuid4(),
        pickup_slot="12:00",
        idempotency_key=str(uuid4()),
        items=items,
    )


def _order_command(items: list[OrderItemInput]) -> PlaceOrderCommand:
    return PlaceOrderCommand(
        tenant_id=uuid4(),
        user_id=uuid4(),
        canteen_id=uuid4(),
        pickup_time="12:00",
        requested_pickup_time="12:00",
        is_takeaway=False,
        idempotency_key=str(uuid4()),
        items=items,
    )


class OrderItemLimitTests(SimpleTestCase):
    def test_domain_policy_counts_units_and_resolves_defaults(self) -> None:
        self.assertEqual(DEFAULT_MAX_ORDER_ITEMS, 5)
        self.assertEqual(resolve_max_items_per_order(None), 5)
        self.assertEqual(resolve_max_items_per_order(0), 5)
        self.assertEqual(resolve_max_items_per_order(-2), 5)
        self.assertEqual(resolve_max_items_per_order(True), 5)
        self.assertEqual(resolve_max_items_per_order("invalid"), 5)
        self.assertEqual(resolve_max_items_per_order(8), 8)
        self.assertEqual(resolve_max_items_per_order("8"), 8)

        self.assertEqual(ensure_max_order_items([1, 1, 1, 1, 1]), 5)
        self.assertEqual(ensure_max_order_items([3, 5], max_items=8), 8)
        with self.assertRaises(MaxOrderItemsExceeded) as raised:
            ensure_max_order_items([4, 2], max_items=5)
        self.assertEqual(raised.exception.max_items, 5)

    def test_menu_item_entity_short_description_validation(self) -> None:
        item = MenuItemEntity(
            name="Idli",
            price=Decimal("40.00"),
            veg_non_veg="VEG",
            category="Breakfast",
            short_description="  Steamed rice cakes  ",
        )
        self.assertEqual(item.short_description, "Steamed rice cakes")

        blank_item = MenuItemEntity(
            name="Vada",
            price=Decimal("30.00"),
            veg_non_veg="VEG",
            category="Breakfast",
            short_description="   ",
        )
        self.assertIsNone(blank_item.short_description)

        max_len_item = MenuItemEntity(
            name="Dosa",
            price=Decimal("60.00"),
            veg_non_veg="VEG",
            category="Breakfast",
            short_description="a" * 200,
        )
        self.assertEqual(len(max_len_item.short_description or ""), 200)

        with self.assertRaises(ValidationDomainException) as bad_type:
            MenuItemEntity(
                name="Dosa",
                price=Decimal("60.00"),
                veg_non_veg="VEG",
                category="Breakfast",
                short_description=123,  # type: ignore[arg-type]
            )
        self.assertEqual(bad_type.exception.code, "INVALID_SHORT_DESCRIPTION")

        with self.assertRaises(ValidationDomainException) as too_long:
            MenuItemEntity(
                name="Dosa",
                price=Decimal("60.00"),
                veg_non_veg="VEG",
                category="Breakfast",
                short_description="a" * 201,
            )
        self.assertEqual(too_long.exception.code, "INVALID_SHORT_DESCRIPTION")

    def test_lunch_slot_config_entity_validates_max_items_per_order(self) -> None:
        self.assertEqual(LunchSlotConfigEntity().max_items_per_order, 5)
        self.assertEqual(LunchSlotConfigEntity(max_items_per_order=8).max_items_per_order, 8)
        for bad in (0, -3, True):
            with self.assertRaises(ValidationDomainException) as ctx:
                LunchSlotConfigEntity(max_items_per_order=bad)  # type: ignore[arg-type]
            self.assertEqual(ctx.exception.code, "INVALID_MAX_ITEMS_PER_ORDER")

    def test_create_payment_intent_rejects_over_canteen_limit_before_side_effects(self) -> None:
        uow_factory = Mock(return_value=MagicMock())
        intent_repo = Mock()
        intent_repo.get_profile_for_checkout.return_value = {"strike_count": 0, "suspended_until": None}
        intent_repo.get_by_idempotency_key.return_value = None
        gateway = Mock()
        command = _payment_command(
            [
                PaymentIntentItemInput(menu_item_id=uuid4(), quantity=4),
                PaymentIntentItemInput(menu_item_id=uuid4(), quantity=2),
            ]
        )
        intent_repo.get_canteen_for_checkout.return_value = {
            "id": command.canteen_id,
            "tenant_id": command.tenant_id,
            "is_active": True,
        }
        intent_repo.get_lunch_slot_config.return_value = {"max_items_per_order": 5}
        use_case = CreatePaymentIntentUseCase(uow_factory, intent_repo, gateway)

        with self.assertRaises(ValidationDomainException) as raised:
            use_case.execute(command)

        self.assertEqual(raised.exception.code, "MAX_ITEMS_EXCEEDED")
        self.assertEqual(raised.exception.http_status, 400)
        self.assertEqual(raised.exception.extra["max_items_per_order"], 5)
        intent_repo.get_active_intents_for_user_canteen.assert_not_called()
        intent_repo.expire_intent_and_release_stock.assert_not_called()
        intent_repo.lock_menu_items.assert_not_called()
        intent_repo.reserve_inventory_stock.assert_not_called()
        intent_repo.create_intent.assert_not_called()
        gateway.create_session.assert_not_called()

    def test_create_payment_intent_respects_custom_limit_and_missing_config_fallback(self) -> None:
        uow_factory = Mock(return_value=MagicMock())
        intent_repo = Mock()
        intent_repo.get_profile_for_checkout.return_value = {"strike_count": 0, "suspended_until": None}
        intent_repo.get_by_idempotency_key.return_value = None
        intent_repo.get_active_intents_for_user_canteen.return_value = []
        intent_repo.lock_menu_items.return_value = []
        command = _payment_command(
            [
                PaymentIntentItemInput(menu_item_id=uuid4(), quantity=4),
                PaymentIntentItemInput(menu_item_id=uuid4(), quantity=4),
            ]
        )
        intent_repo.get_canteen_for_checkout.return_value = {
            "id": command.canteen_id,
            "tenant_id": command.tenant_id,
            "is_active": True,
        }
        intent_repo.get_lunch_slot_config.return_value = {"max_items_per_order": 8}
        use_case = CreatePaymentIntentUseCase(uow_factory, intent_repo, Mock())

        # Passes the 8-item limit and proceeds cleanly to menu lookup
        with self.assertRaises(NotFoundDomainException) as ok_past_limit:
            use_case.execute(command)
        self.assertEqual(ok_past_limit.exception.code, "MENU_ITEM_NOT_FOUND")

        # Missing lunch_slot_configs row falls back safely to 5
        intent_repo.get_lunch_slot_config.return_value = None
        with self.assertRaises(ValidationDomainException) as fallback_over:
            use_case.execute(command)
        self.assertEqual(fallback_over.exception.code, "MAX_ITEMS_EXCEEDED")
        self.assertEqual(fallback_over.exception.extra["max_items_per_order"], 5)

    def test_place_order_enforces_canteen_limit_and_missing_config_default(self) -> None:
        uow_factory = Mock(return_value=MagicMock())
        account_repo = Mock()
        account_repo.get_profile.return_value = {"strike_count": 0, "suspended_until": None}
        canteen_repo = Mock()
        menu_repo = Mock()
        order_repo = Mock()
        order_repo.get_by_idempotency_key.return_value = None
        use_case = PlaceOrderUseCase(
            uow_factory,
            account_repo,
            canteen_repo,
            menu_repo,
            Mock(),
            order_repo,
            Mock(),
            Mock(),
        )
        command = _order_command(
            [
                OrderItemInput(menu_item_id=uuid4(), quantity=4),
                OrderItemInput(menu_item_id=uuid4(), quantity=4),
            ]
        )
        canteen_repo.get_canteen.return_value = {
            "id": command.canteen_id,
            "tenant_id": command.tenant_id,
            "is_active": True,
        }

        # Missing config defaults to 5 -> 8 rejected before menu/stock/order writes
        canteen_repo.get_lunch_slot_config.return_value = None
        with self.assertRaises(ValidationDomainException) as raised:
            use_case.execute(command)
        self.assertEqual(raised.exception.code, "MAX_ITEMS_EXCEEDED")
        self.assertEqual(raised.exception.extra["max_items_per_order"], 5)
        menu_repo.get_menu_items_by_ids.assert_not_called()
        order_repo.create_order.assert_not_called()

        # Canteen configured with 8 -> 8 allowed and reaches menu item lookup
        canteen_repo.get_lunch_slot_config.return_value = {"max_items_per_order": 8}
        menu_repo.get_menu_items_by_ids.return_value = []
        with self.assertRaises(NotFoundDomainException) as ok_past_limit:
            use_case.execute(command)
        self.assertEqual(ok_past_limit.exception.code, "MENU_ITEM_NOT_FOUND")

    def test_max_5_items_per_order_cap_scenarios(self) -> None:
        # 1) Adding up to 5 items (distinct or combined quantities) is allowed
        self.assertEqual(ensure_max_order_items([1, 1, 1, 1, 1], max_items=5), 5)
        self.assertEqual(ensure_max_order_items([2, 3], max_items=5), 5)

        # 2) Adding a 6th item is blocked with exact feedback
        with self.assertRaises(MaxOrderItemsExceeded) as sixth_item_exc:
            ensure_max_order_items([1, 1, 1, 1, 1, 1], max_items=5)
        self.assertEqual(str(sixth_item_exc.exception), "Maximum 5 items allowed per order.")

        # 3) Incrementing an item's quantity beyond 5 is blocked
        for quantities in ([6], [2, 4]):
            with self.assertRaises(MaxOrderItemsExceeded) as inc_exc:
                ensure_max_order_items(quantities, max_items=5)
            self.assertEqual(str(inc_exc.exception), "Maximum 5 items allowed per order.")

        # 4) Limit applies to total cart quantity across items, not individual item quantity
        uow_factory = Mock(return_value=MagicMock())
        account_repo = Mock()
        account_repo.get_profile.return_value = {"strike_count": 0, "suspended_until": None}
        canteen_repo = Mock()
        menu_repo = Mock()
        order_repo = Mock()
        order_repo.get_by_idempotency_key.return_value = None
        use_case = PlaceOrderUseCase(
            uow_factory,
            account_repo,
            canteen_repo,
            menu_repo,
            Mock(),
            order_repo,
            Mock(),
            Mock(),
        )
        command = _order_command(
            [
                OrderItemInput(menu_item_id=uuid4(), quantity=2),
                OrderItemInput(menu_item_id=uuid4(), quantity=2),
                OrderItemInput(menu_item_id=uuid4(), quantity=2),
            ]
        )
        canteen_repo.get_canteen.return_value = {
            "id": command.canteen_id,
            "tenant_id": command.tenant_id,
            "is_active": True,
        }
        canteen_repo.get_lunch_slot_config.return_value = {"max_items_per_order": 5}

        with self.assertRaises(ValidationDomainException) as total_cap_exc:
            use_case.execute(command)
        self.assertEqual(total_cap_exc.exception.code, "MAX_ITEMS_EXCEEDED")
        self.assertEqual(str(total_cap_exc.exception), "Maximum 5 items allowed per order.")
        self.assertEqual(total_cap_exc.exception.extra["max_items_per_order"], 5)
        order_repo.create_order.assert_not_called()
