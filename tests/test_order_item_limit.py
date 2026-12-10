from __future__ import annotations

from datetime import datetime
from unittest import TestCase
from unittest.mock import MagicMock
from uuid import uuid4

from application.orders.consumer_use_cases import (
    OrderItemInput,
    PlaceOrderCommand,
    PlaceOrderUseCase,
)
from domain.common.exceptions import ValidationDomainException
from interface.v1.exceptions import v1_exception_handler


class PlaceOrderItemLimitTests(TestCase):
    def setUp(self) -> None:
        self.uow_factory = MagicMock()
        self.order_repo = MagicMock()
        self.use_case = PlaceOrderUseCase(
            self.uow_factory,
            MagicMock(),
            MagicMock(),
            MagicMock(),
            MagicMock(),
            self.order_repo,
            MagicMock(),
            MagicMock(),
        )

    def _command(self, items: list[OrderItemInput]) -> PlaceOrderCommand:
        return PlaceOrderCommand(
            tenant_id=uuid4(),
            user_id=uuid4(),
            canteen_id=uuid4(),
            pickup_time="12:30",
            requested_pickup_time="12:30",
            is_takeaway=False,
            idempotency_key="order-limit-test",
            items=items,
            now_ist=datetime(2026, 7, 17, 10, 0),
        )

    def test_six_units_across_repeated_lines_are_rejected_before_uow(self) -> None:
        repeated_item_id = uuid4()
        with self.assertRaises(ValidationDomainException) as raised:
            self.use_case.execute(
                self._command(
                    [
                        OrderItemInput(repeated_item_id, 3),
                        OrderItemInput(repeated_item_id, 3),
                    ]
                )
            )

        self.assertEqual(raised.exception.code, "MAX_ITEMS_EXCEEDED")
        self.assertEqual(raised.exception.http_status, 400)
        self.uow_factory.assert_not_called()
        response = v1_exception_handler(raised.exception, {})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data["code"], "MAX_ITEMS_EXCEEDED")

    def test_five_units_are_allowed_and_idempotent_replay_is_preserved(self) -> None:
        existing = {"id": str(uuid4()), "status": "PLACED"}
        self.order_repo.get_by_idempotency_key.return_value = existing

        result = self.use_case.execute(
            self._command(
                [
                    OrderItemInput(uuid4(), 2),
                    OrderItemInput(uuid4(), 3),
                ]
            )
        )

        self.assertEqual(result, existing)
        self.uow_factory.assert_called_once()
