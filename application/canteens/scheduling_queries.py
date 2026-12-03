"""Application query use cases for PRD 1B Smart Prep Slots & Live Queue Status."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Protocol
from uuid import UUID

from domain.canteens.scheduling import (
    ActiveQueueOrder,
    LunchSlotConfigData,
    QueueStatusResult,
    SlotAvailability,
    calculate_live_queue_status,
    evaluate_slots_for_date,
    to_ist,
)
from domain.common.exceptions import ForbiddenDomainException, NotFoundDomainException


@dataclass(frozen=True)
class CanteenScope:
    id: UUID
    tenant_id: UUID
    is_active: bool


class CanteenSchedulingRepository(Protocol):
    def get_canteen(self, canteen_id: UUID) -> CanteenScope | None: ...

    def get_slot_config(self, canteen_id: UUID) -> LunchSlotConfigData | None: ...

    def get_slot_order_counts(
        self, canteen_id: UUID, target_date: date
    ) -> dict[str, int]: ...

    def get_active_orders_for_queue(
        self, canteen_id: UUID
    ) -> list[ActiveQueueOrder]: ...


def _assert_canteen_for_tenant(
    repo: CanteenSchedulingRepository, canteen_id: UUID, actor_tenant_id: UUID
) -> CanteenScope:
    canteen = repo.get_canteen(canteen_id)
    if canteen is None or not canteen.is_active:
        raise NotFoundDomainException("Canteen not found.", code="CANTEEN_NOT_FOUND")
    if canteen.tenant_id != actor_tenant_id:
        raise ForbiddenDomainException("Cross-tenant canteen access is forbidden.")
    return canteen


@dataclass(frozen=True)
class CanteenSlotsResponse:
    canteen_id: UUID
    date: date
    prep_minutes: int
    slots: list[SlotAvailability]
    next_feasible_slot: str | None


class GetCanteenSlots:
    """Return slot availability and next_feasible_slot for a canteen on a date."""

    def __init__(
        self,
        repo: CanteenSchedulingRepository,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._repo = repo
        self._clock = clock or (lambda: datetime.now(UTC))

    def execute(
        self,
        *,
        canteen_id: UUID,
        actor_tenant_id: UUID,
        prep_minutes: int | None = None,
        target_date: date | None = None,
    ) -> CanteenSlotsResponse:
        _assert_canteen_for_tenant(self._repo, canteen_id, actor_tenant_id)
        now_utc = self._clock()
        resolved_date = target_date or to_ist(now_utc).date()

        config = self._repo.get_slot_config(canteen_id) or LunchSlotConfigData()
        resolved_prep = (
            max(8, min(35, int(prep_minutes)))
            if prep_minutes is not None
            else max(8, min(35, int(config.default_prep_time_minutes or 10)))
        )

        slot_counts = self._repo.get_slot_order_counts(canteen_id, resolved_date)
        active_orders = self._repo.get_active_orders_for_queue(canteen_id)
        global_active = sum(
            1 for o in active_orders if o.status in {"PLACED", "ACCEPTED", "PREPARING"}
        )

        slots, next_feasible = evaluate_slots_for_date(
            config,
            target_date=resolved_date,
            now_utc=now_utc,
            prep_minutes=resolved_prep,
            slot_order_counts=slot_counts,
            global_active_orders=global_active,
        )
        return CanteenSlotsResponse(
            canteen_id=canteen_id,
            date=resolved_date,
            prep_minutes=resolved_prep,
            slots=slots,
            next_feasible_slot=next_feasible,
        )


class GetCanteenQueueStatus:
    """Return live queue active_orders, estimated_wait_minutes, and delay_minutes."""

    def __init__(
        self,
        repo: CanteenSchedulingRepository,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._repo = repo
        self._clock = clock or (lambda: datetime.now(UTC))

    def execute(self, *, canteen_id: UUID, actor_tenant_id: UUID) -> QueueStatusResult:
        _assert_canteen_for_tenant(self._repo, canteen_id, actor_tenant_id)
        now_utc = self._clock()
        active_orders = self._repo.get_active_orders_for_queue(canteen_id)
        return calculate_live_queue_status(active_orders, now_utc=now_utc)
