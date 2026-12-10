from __future__ import annotations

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
from domain.common.exceptions import NotFoundDomainException, ValidationDomainException
from domain.orders.policies import MaxOrderItemsExceeded, ensure_max_order_items


class OrderItemLimitTests(SimpleTestCase):
    def test_domain_policy_counts_units_across_lines(self) -> None:
        self.assertEqual(ensure_max_order_items([1, 1, 1, 1, 1]), 5)
        self.assertEqual(ensure_max_order_items([5]), 5)
        with self.assertRaises(MaxOrderItemsExceeded):
            ensure_max_order_items([4, 2])

    def test_create_payment_intent_rejects_over_limit_before_side_effects(self) -> None:
        uow_factory = Mock(return_value=MagicMock())
        intent_repo = Mock()
        use_case = CreatePaymentIntentUseCase(uow_factory, intent_repo, Mock())
        command = CreatePaymentIntentCommand(
            tenant_id=uuid4(),
            user_id=uuid4(),
            canteen_id=uuid4(),
            pickup_slot="12:00",
            idempotency_key=str(uuid4()),
            items=[
                PaymentIntentItemInput(menu_item_id=uuid4(), quantity=4),
                PaymentIntentItemInput(menu_item_id=uuid4(), quantity=2),
            ],
        )

        with self.assertRaises(ValidationDomainException) as raised:
            use_case.execute(command)

        self.assertEqual(raised.exception.code, "MAX_ITEMS_EXCEEDED")
        self.assertEqual(raised.exception.http_status, 400)
        uow_factory.assert_not_called()
        intent_repo.assert_not_called()

    def test_create_payment_intent_allows_five_units(self) -> None:
        uow_factory = Mock(return_value=MagicMock())
        intent_repo = Mock()
        intent_repo.get_profile_for_checkout.return_value = None
        use_case = CreatePaymentIntentUseCase(uow_factory, intent_repo, Mock())
        command = CreatePaymentIntentCommand(
            tenant_id=uuid4(),
            user_id=uuid4(),
            canteen_id=uuid4(),
            pickup_slot="12:00",
            idempotency_key=str(uuid4()),
            items=[PaymentIntentItemInput(menu_item_id=uuid4(), quantity=5)],
        )

        with self.assertRaises(NotFoundDomainException) as raised:
            use_case.execute(command)

        self.assertEqual(raised.exception.code, "PROFILE_NOT_FOUND")
        uow_factory.assert_called_once()

    def test_place_order_rejects_over_limit_before_opening_unit_of_work(self) -> None:
        uow_factory = Mock(return_value=MagicMock())
        order_repo = Mock()
        use_case = PlaceOrderUseCase(
            uow_factory,
            Mock(),
            Mock(),
            Mock(),
            Mock(),
            order_repo,
            Mock(),
            Mock(),
        )
        command = PlaceOrderCommand(
            tenant_id=uuid4(),
            user_id=uuid4(),
            canteen_id=uuid4(),
            pickup_time="12:00",
            requested_pickup_time="12:00",
            is_takeaway=False,
            idempotency_key=str(uuid4()),
            items=[
                OrderItemInput(menu_item_id=uuid4(), quantity=5),
                OrderItemInput(menu_item_id=uuid4(), quantity=1),
            ],
        )

        with self.assertRaises(ValidationDomainException) as raised:
            use_case.execute(command)

        self.assertEqual(raised.exception.code, "MAX_ITEMS_EXCEEDED")
        self.assertEqual(raised.exception.http_status, 400)
        uow_factory.assert_not_called()
        order_repo.assert_not_called()

    def test_place_order_allows_five_single_item_lines(self) -> None:
        uow_factory = Mock(return_value=MagicMock())
        account_repo = Mock()
        account_repo.get_profile.return_value = None
        order_repo = Mock()
        order_repo.get_by_idempotency_key.return_value = None
        use_case = PlaceOrderUseCase(
            uow_factory,
            account_repo,
            Mock(),
            Mock(),
            Mock(),
            order_repo,
            Mock(),
            Mock(),
        )
        command = PlaceOrderCommand(
            tenant_id=uuid4(),
            user_id=uuid4(),
            canteen_id=uuid4(),
            pickup_time="12:00",
            requested_pickup_time="12:00",
            is_takeaway=False,
            idempotency_key=str(uuid4()),
            items=[OrderItemInput(menu_item_id=uuid4(), quantity=1) for _ in range(5)],
        )

        with self.assertRaises(NotFoundDomainException) as raised:
            use_case.execute(command)

        self.assertEqual(raised.exception.code, "PROFILE_NOT_FOUND")
        uow_factory.assert_called_once()
