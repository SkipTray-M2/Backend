"""Consumer canteen use cases: slot availability and live queue status (PRD 1B)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import date, datetime
from typing import Any
from uuid import UUID

from application.ports import CanteenRepository
from domain.canteens.scheduling import (
    IST,
    LunchSlotConfigEntity,
    compute_live_queue_metrics,
    list_slot_availability,
)
from domain.common.exceptions import ForbiddenDomainException, NotFoundDomainException, ValidationDomainException
from domain.orders.policies import (
    MaxOrderItemsExceeded,
    ensure_max_order_items,
    resolve_max_items_per_order,
)


def enforce_canteen_max_order_items(
    quantities: Iterable[int],
    *,
    config_row: Mapping[str, Any] | None,
) -> int:
    """Enforce a canteen's configured max_items_per_order using shared unit counting."""
    limit = resolve_max_items_per_order(
        config_row.get("max_items_per_order") if config_row else None
    )
    try:
        return ensure_max_order_items(quantities, max_items=limit)
    except MaxOrderItemsExceeded as exc:
        raise ValidationDomainException(
            str(exc),
            code="MAX_ITEMS_EXCEEDED",
            extra={"max_items_per_order": exc.max_items},
        ) from exc


def config_entity_from_row(row: dict[str, Any] | None) -> LunchSlotConfigEntity:
    """Convert persisted lunch_slot_configs dict into validated LunchSlotConfigEntity."""
    if row is None:
        return LunchSlotConfigEntity()
    return LunchSlotConfigEntity(
        is_lunch_enabled=bool(row.get("is_lunch_enabled", True)),
        is_sunday_closed=bool(row.get("is_sunday_closed", True)),
        slot_mode=str(row.get("slot_mode", "FIXED")),
        service_start_time=str(row.get("service_start_time", "11:30")),
        service_end_time=str(row.get("service_end_time", "15:00")),
        slot_duration_minutes=int(row.get("slot_duration_minutes", 15)),
        custom_slots=tuple(row.get("custom_slots") or ()),
        disabled_slots=tuple(row.get("disabled_slots") or ()),
        slot_capacities=dict(row.get("slot_capacities") or {}),
        default_slot_capacity=int(row.get("default_slot_capacity", 20)),
        max_concurrent_orders=int(row.get("max_concurrent_orders", 30)),
        min_notice_minutes=int(row.get("min_notice_minutes", 10)),
        order_cutoff_minutes=int(row.get("order_cutoff_minutes", 5)),
        kitchen_parallelism=int(row.get("kitchen_parallelism", 3)),
        max_items_per_order=resolve_max_items_per_order(row.get("max_items_per_order")),
    )


def verify_canteen_in_tenant(canteen_repo: CanteenRepository, *, canteen_id: UUID, tenant_id: UUID) -> dict[str, Any]:
    canteen = canteen_repo.get_canteen(canteen_id)
    if canteen is None:
        raise NotFoundDomainException("Canteen not found.", code="CANTEEN_NOT_FOUND")
    if canteen["tenant_id"] != tenant_id:
        raise ForbiddenDomainException("Access denied to canteen outside your university tenant.")
    return canteen


class GetCanteenSlotsUseCase:
    def __init__(self, canteen_repo: CanteenRepository) -> None:
        self._canteen_repo = canteen_repo

    def execute(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        prep_minutes: int = 10,
        target_date: date | None = None,
        now_ist: datetime | None = None,
    ) -> dict[str, Any]:
        canteen = verify_canteen_in_tenant(self._canteen_repo, canteen_id=canteen_id, tenant_id=tenant_id)
        if not canteen["is_active"]:
            raise ValidationDomainException("Canteen is currently inactive.", code="CANTEEN_INACTIVE")

        current_ist = now_ist or datetime.now(IST)
        chosen_date = target_date or current_ist.date()
        clamped_prep = max(8, min(35, int(prep_minutes)))

        config_row = self._canteen_repo.get_lunch_slot_config(canteen_id)
        config = config_entity_from_row(config_row)
        slot_counts = self._canteen_repo.get_slot_order_counts(canteen_id, chosen_date)
        concurrent_active = self._canteen_repo.count_concurrent_active_orders(canteen_id)

        return list_slot_availability(
            config=config,
            target_date=chosen_date,
            now_ist=current_ist,
            prep_minutes=clamped_prep,
            slot_order_counts=slot_counts,
            concurrent_active_count=concurrent_active,
        )


class GetCanteenQueueStatusUseCase:
    def __init__(self, canteen_repo: CanteenRepository) -> None:
        self._canteen_repo = canteen_repo

    def execute(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        now_ist: datetime | None = None,
    ) -> dict[str, Any]:
        verify_canteen_in_tenant(self._canteen_repo, canteen_id=canteen_id, tenant_id=tenant_id)
        current_ist = now_ist or datetime.now(IST)
        config_row = self._canteen_repo.get_lunch_slot_config(canteen_id)
        config = config_entity_from_row(config_row)
        active_orders = self._canteen_repo.list_active_orders_for_canteen(canteen_id)
        metrics = compute_live_queue_metrics(
            active_orders=active_orders,
            kitchen_parallelism=config.kitchen_parallelism,
            now_ist=current_ist,
        )
        return {"canteen_id": canteen_id, **metrics}
