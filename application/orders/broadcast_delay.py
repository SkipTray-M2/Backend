"""Canteen Admin prep delay broadcast use case (PRD 3B / 2B — Dev 3)."""

from __future__ import annotations

import logging
from typing import Any, Callable
from uuid import UUID

from application.common.uow import UnitOfWork
from application.notifications.dispatch_push import DispatchOrderNotification
from application.ports import OrderRepository
from domain.common.exceptions import ForbiddenDomainException, ValidationDomainException
from domain.orders.state_machine import validate_delay_broadcast

logger = logging.getLogger(__name__)

DELAY_BROADCAST_STATUSES: tuple[str, ...] = ("ACCEPTED", "PREPARING")


class BroadcastPrepDelayAlert:
    """Shift target_ready_by_time for ACCEPTED/PREPARING orders in a slot, log audit, and notify."""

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
        actor_id: UUID | None,
        slot_label: str,
        delay_minutes: int,
        reason: str,
    ) -> dict[str, Any]:
        if actor_canteen_id is None:
            raise ForbiddenDomainException("Actor is not assigned to a canteen.")
        if actor_id is None:
            raise ForbiddenDomainException("Authenticated actor_id is required to broadcast a delay.")

        cleaned_slot = (slot_label or "").strip()
        if not cleaned_slot:
            raise ValidationDomainException("slot_label is required.", code="INVALID_SLOT_LABEL")

        cleaned_reason = validate_delay_broadcast(delay_minutes, reason)

        with self._uow_factory():
            affected_orders = self._order_repo.list_orders_for_delay_broadcast(
                tenant_id=tenant_id,
                canteen_id=actor_canteen_id,
                slot_label=cleaned_slot,
                statuses=DELAY_BROADCAST_STATUSES,
                for_update=True,
            )
            affected_ids = [order["id"] for order in affected_orders]

            if affected_ids:
                self._order_repo.shift_orders_target_ready_by_time(
                    order_ids=affected_ids,
                    delay_minutes=delay_minutes,
                )

            delay_log = self._order_repo.create_order_delay_log(
                tenant_id=tenant_id,
                canteen_id=actor_canteen_id,
                slot_label=cleaned_slot,
                delay_minutes=delay_minutes,
                reason=cleaned_reason,
                affected_orders_count=len(affected_ids),
                broadcast_by=actor_id,
            )

        notifications_failed = 0
        for order in affected_orders:
            order_num = order.get("order_number")
            try:
                self._dispatch_notification.execute(
                    user_id=order["user_id"],
                    order_id=order["id"],
                    order_number=order_num,
                    status="DELAY_ALERT",
                    title=f"Order #{order_num} Preparation Delayed",
                    message=(
                        f"Preparation for pickup slot {cleaned_slot} is delayed by "
                        f"{delay_minutes} minute(s): {cleaned_reason}"
                    ),
                    data={
                        "order_id": str(order["id"]),
                        "status": "DELAY_ALERT",
                        "slot_label": cleaned_slot,
                        "delay_minutes": delay_minutes,
                    },
                )
            except Exception as exc:
                notifications_failed += 1
                logger.warning("Post-commit delay notification failed: %s", type(exc).__name__)

        return {
            "delay_log_id": delay_log["id"],
            "slot_label": cleaned_slot,
            "delay_minutes": delay_minutes,
            "reason": cleaned_reason,
            "affected_orders_count": len(affected_ids),
            "affected_order_ids": affected_ids,
            "notifications_attempted": len(affected_orders),
            "notifications_failed": notifications_failed,
        }
