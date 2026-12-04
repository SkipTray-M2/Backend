"""Canteen Admin batch order preparation use case (PRD 3B / 2B — Dev 3)."""

from __future__ import annotations

from datetime import datetime, timezone
import logging
from typing import Any, Callable
from uuid import UUID

from application.common.uow import UnitOfWork
from application.notifications.dispatch_push import DispatchOrderNotification
from application.ports import OrderRepository
from domain.common.exceptions import ForbiddenDomainException, NotFoundDomainException
from domain.orders.state_machine import (
    validate_admin_status_transition,
    validate_batch_prepare_inputs,
)

logger = logging.getLogger(__name__)


class BatchPrepareOrders:
    """Atomically transition a batch of ACCEPTED orders to PREPARING."""

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        order_repo: OrderRepository,
        dispatch_notification: DispatchOrderNotification,
    ) -> None:
        self._uow_factory = uow_factory
        self._order_repo = order_repo
        self._dispatch_notification = dispatch_notification

    def execute(
        self,
        *,
        tenant_id: UUID,
        actor_canteen_id: UUID | None,
        order_ids: list[UUID],
        now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        if actor_canteen_id is None:
            raise ForbiddenDomainException("Actor is not assigned to a canteen.")

        validate_batch_prepare_inputs(order_ids)
        sorted_ids = sorted(order_ids)
        current_utc = now_utc or datetime.now(timezone.utc)

        with self._uow_factory():
            locked_orders = self._order_repo.get_orders_by_ids(sorted_ids, for_update=True)
            orders_by_id = {order["id"]: order for order in locked_orders}

            for oid in sorted_ids:
                order = orders_by_id.get(oid)
                if order is None or order["tenant_id"] != tenant_id:
                    raise NotFoundDomainException(f"Order '{oid}' not found.", code="ORDER_NOT_FOUND")
                if order["canteen_id"] != actor_canteen_id:
                    raise ForbiddenDomainException(
                        "Cannot batch-prepare orders belonging to another canteen."
                    )
                validate_admin_status_transition(order["status"], "PREPARING")

            updated_orders = self._order_repo.batch_mark_orders_preparing(
                order_ids=sorted_ids,
                preparation_started_at=current_utc,
            )

        for order in locked_orders:
            order_num = order.get("order_number")
            try:
                self._dispatch_notification.execute(
                    user_id=order["user_id"],
                    order_id=order["id"],
                    order_number=order_num,
                    status="PREPARING",
                    title=f"Order #{order_num} Preparing",
                    message=f"Your order #{order_num} is now being prepared.",
                    data={"order_id": str(order["id"]), "status": "PREPARING"},
                )
            except Exception as exc:
                logger.warning("Post-commit batch notification failed: %s", type(exc).__name__)

        return {
            "status": "PREPARING",
            "updated_count": len(updated_orders),
            "order_ids": [o["id"] for o in updated_orders],
            "orders": updated_orders,
        }
