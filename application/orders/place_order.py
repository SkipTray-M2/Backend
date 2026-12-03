"""Application use case for atomic consumer order placement (PRD 1B Section 3.1)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from application.common.uow import UnitOfWork
from domain.accounts.strikes import ensure_user_not_suspended
from domain.canteens.scheduling import (
    LunchSlotConfigData,
    compute_prep_minutes,
    to_ist,
    validate_requested_slot,
)
from domain.common.exceptions import (
    DomainException,
    ForbiddenDomainException,
    NotFoundDomainException,
    ValidationDomainException,
)
from domain.orders.state_machine import PricedOrderLine, compute_order_tax_and_total


class ItemSoldOutException(DomainException):
    def __init__(self, item_name: str) -> None:
        super().__init__(
            f"'{item_name}' is currently sold out.",
            code="ITEM_SOLD_OUT",
            http_status=409,
        )


class InsufficientStockException(DomainException):
    def __init__(self, product_name: str) -> None:
        super().__init__(
            f"Insufficient inventory stock for '{product_name}'.",
            code="INSUFFICIENT_STOCK",
            http_status=409,
        )


@dataclass(frozen=True)
class PlaceOrderItemInput:
    menu_item_id: UUID
    quantity: int


@dataclass(frozen=True)
class PlaceOrderCommand:
    user_id: UUID
    tenant_id: UUID
    canteen_id: UUID
    pickup_time: str
    requested_pickup_time: datetime | None
    is_takeaway: bool
    idempotency_key: UUID
    items: list[PlaceOrderItemInput]


@dataclass(frozen=True)
class OrderItemDTO:
    id: UUID
    menu_item_id: UUID
    quantity: int
    unit_price: Decimal


@dataclass(frozen=True)
class OrderDetailDTO:
    id: UUID
    tenant_id: UUID
    canteen_id: UUID
    user_id: UUID
    status: str
    order_number: int
    pickup_time: str
    requested_pickup_time: datetime | None
    estimated_prep_duration_minutes: int
    planned_prep_start_time: datetime | None
    target_ready_by_time: datetime | None
    is_takeaway: bool
    total_tax_amount: Decimal
    created_at: datetime
    items: list[OrderItemDTO]


@dataclass(frozen=True)
class ConsumerStrikeState:
    strike_count: int
    suspended_until: datetime | None


@dataclass(frozen=True)
class CanteenInfo:
    id: UUID
    tenant_id: UUID
    is_active: bool


@dataclass(frozen=True)
class LockedMenuItem:
    id: UUID
    tenant_id: UUID
    canteen_id: UUID
    name: str
    price: Decimal
    prep_time_minutes: int
    gst_rate_percent: Decimal | None
    is_sold_out: bool
    inv_product_id: UUID | None


@dataclass(frozen=True)
class LockedInvProduct:
    id: UUID
    product_name: str
    current_stock: Decimal


@dataclass(frozen=True)
class CanteenTaxInfo:
    gst_rate_percent: Decimal
    is_tax_inclusive: bool


class PushNotificationGateway(Protocol):
    def send_order_notification(
        self,
        *,
        user_id: UUID,
        order_id: UUID,
        order_number: int,
        status: str,
        title: str,
        message: str,
    ) -> None: ...


class PlaceOrderRepository(Protocol):
    def get_by_idempotency_key(
        self, idempotency_key: UUID
    ) -> OrderDetailDTO | None: ...

    def get_consumer_strike_state(
        self, user_id: UUID
    ) -> ConsumerStrikeState | None: ...

    def get_canteen(self, canteen_id: UUID) -> CanteenInfo | None: ...

    def get_slot_config_for_update(
        self, canteen_id: UUID
    ) -> LunchSlotConfigData | None: ...

    def get_menu_items_for_update(
        self, item_ids_asc: list[UUID]
    ) -> list[LockedMenuItem]: ...

    def get_inv_products_for_update(
        self, product_ids_asc: list[UUID]
    ) -> list[LockedInvProduct]: ...

    def get_canteen_tax_config(self, canteen_id: UUID) -> CanteenTaxInfo | None: ...

    def get_slot_order_counts(
        self, canteen_id: UUID, target_date: date
    ) -> dict[str, int]: ...

    def get_global_active_order_count(self, canteen_id: UUID) -> int: ...

    def next_daily_order_number(self, canteen_id: UUID, seq_date: date) -> int: ...

    def deduct_inventory_for_sale(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        product_id: UUID,
        quantity: Decimal,
        new_stock: Decimal,
        order_id: UUID,
        actor_id: UUID,
        now_utc: datetime,
    ) -> None: ...

    def mark_menu_items_sold_out_for_product(
        self, *, canteen_id: UUID, product_id: UUID, now_utc: datetime
    ) -> None: ...

    def create_order_with_items(
        self,
        *,
        order_id: UUID,
        tenant_id: UUID,
        canteen_id: UUID,
        user_id: UUID,
        order_number: int,
        pickup_time: str,
        requested_pickup_time: datetime,
        estimated_prep_duration_minutes: int,
        planned_prep_start_time: datetime,
        target_ready_by_time: datetime,
        idempotency_key: UUID,
        is_takeaway: bool,
        total_tax_amount: Decimal,
        items: list[tuple[UUID, int, Decimal]],
    ) -> OrderDetailDTO: ...

    def create_notification(
        self,
        *,
        user_id: UUID,
        order_id: UUID,
        order_number: int,
        status: str,
        title: str,
        message: str,
    ) -> None: ...


class PlaceOrder:
    """Atomic consumer order placement use case."""

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        repo: PlaceOrderRepository,
        push_gateway: PushNotificationGateway | None = None,
        clock: Callable[[], datetime] | None = None,
        id_generator: Callable[[], UUID] | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._repo = repo
        self._push_gateway = push_gateway
        self._clock = clock or (lambda: datetime.now(UTC))
        self._id_gen = id_generator

    def execute(self, cmd: PlaceOrderCommand) -> OrderDetailDTO:
        if not cmd.items:
            raise ValidationDomainException(
                "Order must contain at least one menu item.",
                code="EMPTY_ITEMS",
            )

        aggregated_qty: dict[UUID, int] = {}
        for entry in cmd.items:
            if entry.quantity <= 0:
                raise ValidationDomainException(
                    "Item quantity must be at least 1.",
                    code="INVALID_QUANTITY",
                )
            aggregated_qty[entry.menu_item_id] = (
                aggregated_qty.get(entry.menu_item_id, 0) + entry.quantity
            )

        now_utc = self._clock()
        if now_utc.tzinfo is None:
            now_utc = now_utc.replace(tzinfo=UTC)
        today_ist = to_ist(now_utc).date()
        target_date = (
            to_ist(cmd.requested_pickup_time).date()
            if cmd.requested_pickup_time is not None
            else today_ist
        )

        # Fast-path idempotency check
        existing = self._repo.get_by_idempotency_key(cmd.idempotency_key)
        if existing is not None:
            if existing.user_id != cmd.user_id:
                raise ForbiddenDomainException(
                    "Idempotency key belongs to another user."
                )
            return existing

        with self._uow_factory():
            existing = self._repo.get_by_idempotency_key(cmd.idempotency_key)
            if existing is not None:
                if existing.user_id != cmd.user_id:
                    raise ForbiddenDomainException(
                        "Idempotency key belongs to another user."
                    )
                return existing

            strike_state = self._repo.get_consumer_strike_state(cmd.user_id)
            if strike_state is None:
                raise NotFoundDomainException(
                    "User profile not found.", code="PROFILE_NOT_FOUND"
                )
            ensure_user_not_suspended(
                strike_count=strike_state.strike_count,
                suspended_until=strike_state.suspended_until,
                now_utc=now_utc,
            )

            canteen = self._repo.get_canteen(cmd.canteen_id)
            if canteen is None or not canteen.is_active:
                raise NotFoundDomainException(
                    "Canteen not found.", code="CANTEEN_NOT_FOUND"
                )
            if canteen.tenant_id != cmd.tenant_id:
                raise ForbiddenDomainException(
                    "Cross-tenant canteen access is forbidden."
                )

            slot_config = (
                self._repo.get_slot_config_for_update(cmd.canteen_id)
                or LunchSlotConfigData()
            )

            sorted_item_ids = sorted(aggregated_qty.keys(), key=str)
            locked_items = self._repo.get_menu_items_for_update(sorted_item_ids)
            item_map = {item.id: item for item in locked_items}
            if len(item_map) != len(sorted_item_ids):
                raise ValidationDomainException(
                    "One or more menu items were not found.",
                    code="INVALID_MENU_ITEM",
                )

            product_demand: dict[UUID, int] = {}
            prep_times: list[int] = []
            total_qty = 0
            for item_id in sorted_item_ids:
                item = item_map[item_id]
                if item.canteen_id != cmd.canteen_id or item.tenant_id != cmd.tenant_id:
                    raise ValidationDomainException(
                        "All ordered items must belong to the selected canteen.",
                        code="INVALID_MENU_ITEM",
                    )
                if item.is_sold_out:
                    raise ItemSoldOutException(item.name)
                qty = aggregated_qty[item_id]
                total_qty += qty
                prep_times.append(max(1, int(item.prep_time_minutes or 10)))
                if item.inv_product_id is not None:
                    product_demand[item.inv_product_id] = (
                        product_demand.get(item.inv_product_id, 0) + qty
                    )

            sorted_product_ids = sorted(product_demand.keys(), key=str)
            locked_products = (
                self._repo.get_inv_products_for_update(sorted_product_ids)
                if sorted_product_ids
                else []
            )
            product_map = {p.id: p for p in locked_products}

            prep_minutes = compute_prep_minutes(
                prep_times,
                total_qty,
                default_prep_minutes=slot_config.default_prep_time_minutes,
            )
            slot_counts = self._repo.get_slot_order_counts(cmd.canteen_id, target_date)
            global_active = self._repo.get_global_active_order_count(cmd.canteen_id)
            schedule = validate_requested_slot(
                slot_config,
                target_date=target_date,
                slot_label=cmd.pickup_time,
                now_utc=now_utc,
                prep_minutes=prep_minutes,
                slot_order_counts=slot_counts,
                global_active_orders=global_active,
            )

            import uuid as _uuid

            new_order_id = self._id_gen() if self._id_gen is not None else _uuid.uuid4()
            order_number = self._repo.next_daily_order_number(cmd.canteen_id, today_ist)

            for prod_id in sorted_product_ids:
                prod = product_map.get(prod_id)
                if prod is None:
                    continue
                needed = Decimal(product_demand[prod_id])
                if prod.current_stock < needed:
                    raise InsufficientStockException(prod.product_name)
                new_stock = prod.current_stock - needed
                self._repo.deduct_inventory_for_sale(
                    tenant_id=cmd.tenant_id,
                    canteen_id=cmd.canteen_id,
                    product_id=prod.id,
                    quantity=needed,
                    new_stock=new_stock,
                    order_id=new_order_id,
                    actor_id=cmd.user_id,
                    now_utc=now_utc,
                )
                if new_stock == Decimal(0):
                    self._repo.mark_menu_items_sold_out_for_product(
                        canteen_id=cmd.canteen_id,
                        product_id=prod.id,
                        now_utc=now_utc,
                    )

            tax_cfg = self._repo.get_canteen_tax_config(
                cmd.canteen_id
            ) or CanteenTaxInfo(
                gst_rate_percent=Decimal("5.00"),
                is_tax_inclusive=True,
            )
            priced_lines = [
                PricedOrderLine(
                    unit_price=item_map[item_id].price,
                    quantity=aggregated_qty[item_id],
                    gst_rate_percent=item_map[item_id].gst_rate_percent,
                )
                for item_id in sorted_item_ids
            ]
            _, total_tax, _ = compute_order_tax_and_total(
                priced_lines,
                canteen_gst_rate_percent=tax_cfg.gst_rate_percent,
                is_tax_inclusive=tax_cfg.is_tax_inclusive,
            )

            line_tuples = [
                (item_id, aggregated_qty[item_id], item_map[item_id].price)
                for item_id in sorted_item_ids
            ]
            created_order = self._repo.create_order_with_items(
                order_id=new_order_id,
                tenant_id=cmd.tenant_id,
                canteen_id=cmd.canteen_id,
                user_id=cmd.user_id,
                order_number=order_number,
                pickup_time=schedule.slot_label,
                requested_pickup_time=schedule.requested_pickup_time,
                estimated_prep_duration_minutes=schedule.estimated_prep_duration_minutes,
                planned_prep_start_time=schedule.planned_prep_start_time,
                target_ready_by_time=schedule.target_ready_by_time,
                idempotency_key=cmd.idempotency_key,
                is_takeaway=cmd.is_takeaway,
                total_tax_amount=total_tax,
                items=line_tuples,
            )

            notif_title = f"Order #{order_number} Placed"
            notif_msg = (
                f"Your order #{order_number} for {schedule.slot_label} has been placed."
            )
            self._repo.create_notification(
                user_id=cmd.user_id,
                order_id=created_order.id,
                order_number=order_number,
                status="PLACED",
                title=notif_title,
                message=notif_msg,
            )

        if self._push_gateway is not None:
            self._push_gateway.send_order_notification(
                user_id=cmd.user_id,
                order_id=created_order.id,
                order_number=order_number,
                status="PLACED",
                title=notif_title,
                message=notif_msg,
            )

        return created_order
