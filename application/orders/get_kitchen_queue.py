"""Canteen Admin live kitchen queue CQRS read use case (PRD 3B — Dev 3)."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from application.canteens.consumer_use_cases import (
    config_entity_from_row,
    verify_canteen_in_tenant,
)
from application.ports import CanteenRepository, OrderRepository
from domain.canteens.scheduling import IST, compute_live_queue_metrics
from domain.common.exceptions import ForbiddenDomainException, ValidationDomainException
from domain.tenants.entities import ACTIVE_ORDER_STATUSES


class GetKitchenQueueUseCase:
    """Read-only CQRS use case for the canteen live kitchen queue and metrics."""

    def __init__(self, canteen_repo: CanteenRepository, order_repo: OrderRepository) -> None:
        self._canteen_repo = canteen_repo
        self._order_repo = order_repo

    def execute(
        self,
        *,
        tenant_id: UUID,
        actor_canteen_id: UUID | None,
        status_filter: str | None = None,
        pickup_time: str | None = None,
        now_ist: datetime | None = None,
    ) -> dict[str, Any]:
        if actor_canteen_id is None:
            raise ForbiddenDomainException("Actor is not assigned to a canteen.")

        verify_canteen_in_tenant(
            self._canteen_repo,
            canteen_id=actor_canteen_id,
            tenant_id=tenant_id,
        )

        normalized_status: str | None = None
        if status_filter is not None and status_filter.strip():
            normalized_status = status_filter.strip().upper()
            if normalized_status not in ACTIVE_ORDER_STATUSES:
                raise ValidationDomainException(
                    "status must be one of PLACED, ACCEPTED, PREPARING, or READY.",
                    code="INVALID_ORDER_STATUS_FILTER",
                )

        normalized_pickup = pickup_time.strip() if pickup_time and pickup_time.strip() else None

        all_active_orders = self._order_repo.list_kitchen_queue_orders(
            tenant_id=tenant_id,
            canteen_id=actor_canteen_id,
            statuses=ACTIVE_ORDER_STATUSES,
        )

        current_ist = now_ist or datetime.now(IST)
        config = config_entity_from_row(self._canteen_repo.get_lunch_slot_config(actor_canteen_id))
        metrics = compute_live_queue_metrics(
            active_orders=all_active_orders,
            kitchen_parallelism=config.kitchen_parallelism,
            now_ist=current_ist,
        )

        by_status = {s: 0 for s in ACTIVE_ORDER_STATUSES}
        for order in all_active_orders:
            st = order.get("status")
            if st in by_status:
                by_status[st] += 1

        filtered_orders = [
            order
            for order in all_active_orders
            if (normalized_status is None or order.get("status") == normalized_status)
            and (normalized_pickup is None or order.get("pickup_time") == normalized_pickup)
        ]

        return {
            "canteen_id": actor_canteen_id,
            "metrics": {
                **metrics,
                "by_status": by_status,
            },
            "orders": filtered_orders,
        }
