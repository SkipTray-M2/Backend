"""Application use cases for PRD 1B One-Tap Reorder Preview and Execution."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from application.orders.place_order import (
    OrderDetailDTO,
    PlaceOrder,
    PlaceOrderCommand,
    PlaceOrderItemInput,
)
from domain.canteens.scheduling import (
    LunchSlotConfigData,
    compute_prep_minutes,
    evaluate_slots_for_date,
    to_ist,
)
from domain.common.exceptions import (
    DomainException,
    ForbiddenDomainException,
    NotFoundDomainException,
    ValidationDomainException,
)


@dataclass(frozen=True)
class ReorderSourceItem:
    menu_item_id: UUID
    quantity: int
    previous_unit_price: Decimal | None


@dataclass(frozen=True)
class ReorderSourceData:
    source_type: str
    source_id: UUID
    tenant_id: UUID
    user_id: UUID
    canteen_id: UUID
    status: str | None
    favorite_type: str | None
    items: list[ReorderSourceItem]


@dataclass(frozen=True)
class CurrentMenuItemInfo:
    id: UUID
    name: str
    price: Decimal
    prep_time_minutes: int
    is_sold_out: bool


@dataclass(frozen=True)
class ReorderPreviewItemDTO:
    menu_item_id: UUID
    name: str
    quantity: int
    previous_unit_price: Decimal | None
    current_unit_price: Decimal
    price_changed: bool
    is_sold_out: bool


@dataclass(frozen=True)
class ReorderPreviewResult:
    source_type: str
    source_id: UUID
    canteen_id: UUID
    items: list[ReorderPreviewItemDTO]
    has_price_changes: bool
    has_sold_out_items: bool
    next_feasible_slot: str | None


class ReorderRepository(Protocol):
    def get_order_source(self, order_id: UUID) -> ReorderSourceData | None: ...

    def get_preset_source(self, favorite_id: UUID) -> ReorderSourceData | None: ...

    def get_current_menu_items(
        self, canteen_id: UUID, item_ids: list[UUID]
    ) -> dict[UUID, CurrentMenuItemInfo]: ...

    def get_slot_config(self, canteen_id: UUID) -> LunchSlotConfigData | None: ...

    def get_slot_order_counts(
        self, canteen_id: UUID, target_date: date
    ) -> dict[str, int]: ...

    def get_global_active_order_count(self, canteen_id: UUID) -> int: ...


def _load_validated_source(
    repo: ReorderRepository,
    *,
    source_type: str,
    source_id: UUID,
    user_id: UUID,
    tenant_id: UUID,
) -> ReorderSourceData:
    normalized = (source_type or "").strip().upper()
    if normalized == "ORDER":
        src = repo.get_order_source(source_id)
        if src is None:
            raise NotFoundDomainException(
                "Source order not found.", code="ORDER_NOT_FOUND"
            )
        if src.user_id != user_id or src.tenant_id != tenant_id:
            raise ForbiddenDomainException("You cannot reorder another user's order.")
        if src.status != "COLLECTED":
            raise DomainException(
                "Only COLLECTED orders can be reordered.",
                code="ORDER_NOT_COLLECTED",
                http_status=409,
            )
        return src

    if normalized == "PRESET":
        src = repo.get_preset_source(source_id)
        if src is None:
            raise NotFoundDomainException(
                "Preset favorite not found.", code="PRESET_NOT_FOUND"
            )
        if src.user_id != user_id or src.tenant_id != tenant_id:
            raise ForbiddenDomainException("You cannot reorder another user's preset.")
        if src.favorite_type != "PRESET":
            raise ValidationDomainException(
                "Source favorite must be of type PRESET.",
                code="INVALID_SOURCE_TYPE",
            )
        return src

    raise ValidationDomainException(
        "source_type must be ORDER or PRESET.",
        code="INVALID_SOURCE_TYPE",
    )


def _compute_next_slot(
    repo: ReorderRepository,
    *,
    canteen_id: UUID,
    prep_times: list[int],
    total_qty: int,
    now_utc: datetime,
) -> str | None:
    config = repo.get_slot_config(canteen_id) or LunchSlotConfigData()
    today_ist = to_ist(now_utc).date()
    prep_minutes = compute_prep_minutes(
        prep_times,
        total_qty,
        default_prep_minutes=config.default_prep_time_minutes,
    )
    slot_counts = repo.get_slot_order_counts(canteen_id, today_ist)
    global_active = repo.get_global_active_order_count(canteen_id)
    try:
        _, next_slot = evaluate_slots_for_date(
            config,
            target_date=today_ist,
            now_utc=now_utc,
            prep_minutes=prep_minutes,
            slot_order_counts=slot_counts,
            global_active_orders=global_active,
        )
        return next_slot
    except DomainException:
        return None


class OneTapReorderPreview:
    def __init__(
        self,
        repo: ReorderRepository,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._repo = repo
        self._clock = clock or (lambda: datetime.now(UTC))

    def execute(
        self,
        *,
        source_type: str,
        source_id: UUID,
        user_id: UUID,
        tenant_id: UUID,
    ) -> ReorderPreviewResult:
        src = _load_validated_source(
            self._repo,
            source_type=source_type,
            source_id=source_id,
            user_id=user_id,
            tenant_id=tenant_id,
        )
        item_ids = [it.menu_item_id for it in src.items]
        current_map = self._repo.get_current_menu_items(src.canteen_id, item_ids)

        preview_items: list[ReorderPreviewItemDTO] = []
        prep_times: list[int] = []
        total_qty = 0
        has_price_changes = False
        has_sold_out_items = False

        for src_item in src.items:
            cur = current_map.get(src_item.menu_item_id)
            if cur is None:
                has_sold_out_items = True
                preview_items.append(
                    ReorderPreviewItemDTO(
                        menu_item_id=src_item.menu_item_id,
                        name="Unavailable Item",
                        quantity=src_item.quantity,
                        previous_unit_price=src_item.previous_unit_price,
                        current_unit_price=src_item.previous_unit_price
                        or Decimal("0.00"),
                        price_changed=False,
                        is_sold_out=True,
                    )
                )
                continue

            changed = (
                src_item.previous_unit_price is not None
                and cur.price != src_item.previous_unit_price
            )
            if changed:
                has_price_changes = True
            if cur.is_sold_out:
                has_sold_out_items = True
            else:
                prep_times.append(max(1, int(cur.prep_time_minutes or 10)))
                total_qty += src_item.quantity

            preview_items.append(
                ReorderPreviewItemDTO(
                    menu_item_id=cur.id,
                    name=cur.name,
                    quantity=src_item.quantity,
                    previous_unit_price=src_item.previous_unit_price,
                    current_unit_price=cur.price,
                    price_changed=changed,
                    is_sold_out=cur.is_sold_out,
                )
            )

        now_utc = self._clock()
        if now_utc.tzinfo is None:
            now_utc = now_utc.replace(tzinfo=UTC)

        next_slot = _compute_next_slot(
            self._repo,
            canteen_id=src.canteen_id,
            prep_times=prep_times,
            total_qty=max(1, total_qty),
            now_utc=now_utc,
        )

        return ReorderPreviewResult(
            source_type=src.source_type,
            source_id=src.source_id,
            canteen_id=src.canteen_id,
            items=preview_items,
            has_price_changes=has_price_changes,
            has_sold_out_items=has_sold_out_items,
            next_feasible_slot=next_slot,
        )


@dataclass(frozen=True)
class OneTapReorderCommand:
    source_type: str
    source_id: UUID
    user_id: UUID
    tenant_id: UUID
    pickup_time: str | None
    is_takeaway: bool
    exclude_item_ids: list[UUID]
    idempotency_key: UUID


class OneTapReorder:
    def __init__(
        self,
        repo: ReorderRepository,
        place_order_use_case: PlaceOrder,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._repo = repo
        self._place_order = place_order_use_case
        self._clock = clock or (lambda: datetime.now(UTC))

    def execute(self, cmd: OneTapReorderCommand) -> OrderDetailDTO:
        src = _load_validated_source(
            self._repo,
            source_type=cmd.source_type,
            source_id=cmd.source_id,
            user_id=cmd.user_id,
            tenant_id=cmd.tenant_id,
        )
        excluded = set(cmd.exclude_item_ids)
        remaining_items = [
            PlaceOrderItemInput(menu_item_id=it.menu_item_id, quantity=it.quantity)
            for it in src.items
            if it.menu_item_id not in excluded
        ]
        if not remaining_items:
            raise ValidationDomainException(
                "No items remain after exclusions.",
                code="EMPTY_ITEMS",
            )

        selected_slot = (cmd.pickup_time or "").strip() or None
        if selected_slot is None:
            current_map = self._repo.get_current_menu_items(
                src.canteen_id, [i.menu_item_id for i in remaining_items]
            )
            prep_times = [
                max(1, int(current_map[i.menu_item_id].prep_time_minutes or 10))
                for i in remaining_items
                if i.menu_item_id in current_map
            ]
            total_qty = sum(i.quantity for i in remaining_items)
            now_utc = self._clock()
            if now_utc.tzinfo is None:
                now_utc = now_utc.replace(tzinfo=UTC)
            selected_slot = _compute_next_slot(
                self._repo,
                canteen_id=src.canteen_id,
                prep_times=prep_times,
                total_qty=total_qty,
                now_utc=now_utc,
            )
            if selected_slot is None:
                raise DomainException(
                    "No feasible pickup slot is available for reorder today.",
                    code="NO_FEASIBLE_SLOT",
                    http_status=409,
                )

        return self._place_order.execute(
            PlaceOrderCommand(
                user_id=cmd.user_id,
                tenant_id=cmd.tenant_id,
                canteen_id=src.canteen_id,
                pickup_time=selected_slot,
                requested_pickup_time=None,
                is_takeaway=cmd.is_takeaway,
                idempotency_key=cmd.idempotency_key,
                items=remaining_items,
            )
        )
