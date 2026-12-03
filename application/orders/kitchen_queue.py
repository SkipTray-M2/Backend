"""Application use cases for PRD 2B Staff Kitchen Queue, Transitions, and Delay Broadcast."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from application.common.uow import UnitOfWork
from application.orders.consumer_orders import CancelableOrderItem
from application.orders.place_order import (
    LockedInvProduct,
    OrderDetailDTO,
    PushNotificationGateway,
)
from domain.common.exceptions import (
    ForbiddenDomainException,
    NotFoundDomainException,
    ValidationDomainException,
)
from domain.orders.state_machine import validate_order_transition

MAX_DELAY_MINUTES = 120
MIN_DELAY_REASON_LENGTH = 3


@dataclass(frozen=True)
class KitchenActor:
    user_id: UUID
    tenant_id: UUID
    canteen_id: UUID | None
    role: str


@dataclass(frozen=True)
class DelayLogDTO:
    id: UUID
    canteen_id: UUID
    slot_label: str
    delay_minutes: int
    reason: str
    affected_orders_count: int
    created_at: datetime


class KitchenOrderRepository(Protocol):
    def list_kitchen_queue(
        self, *, tenant_id: UUID, canteen_id: UUID
    ) -> list[OrderDetailDTO]: ...

    def get_order_for_update(self, order_id: UUID) -> OrderDetailDTO | None: ...

    def update_order_status(
        self,
        *,
        order_id: UUID,
        new_status: str,
        accepted_at: datetime | None = None,
        preparation_started_at: datetime | None = None,
        ready_at: datetime | None = None,
        cancellation_reason: str | None = None,
    ) -> OrderDetailDTO: ...

    def get_order_items_with_products(
        self, order_id: UUID
    ) -> list[CancelableOrderItem]: ...

    def get_inv_products_for_update(
        self, product_ids_asc: list[UUID]
    ) -> list[LockedInvProduct]: ...

    def restore_inventory_for_reject(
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

    def unmark_menu_items_sold_out_for_product(
        self, *, canteen_id: UUID, product_id: UUID, now_utc: datetime
    ) -> None: ...

    def get_active_orders_for_slot_update(
        self, *, tenant_id: UUID, canteen_id: UUID, slot_label: str
    ) -> list[OrderDetailDTO]: ...

    def shift_order_target_ready_time(
        self, *, order_id: UUID, new_target_ready_by_time: datetime
    ) -> None: ...

    def create_delay_log(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        slot_label: str,
        delay_minutes: int,
        reason: str,
        affected_orders_count: int,
        broadcast_by: UUID,
    ) -> DelayLogDTO: ...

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


def _assert_kitchen_scope(
    actor: KitchenActor, tenant_id: UUID, canteen_id: UUID
) -> None:
    if (
        actor.canteen_id is None
        or actor.tenant_id != tenant_id
        or actor.canteen_id != canteen_id
    ):
        raise ForbiddenDomainException(
            "You do not have permission to manage orders for this canteen."
        )


class GetKitchenQueue:
    def __init__(self, repo: KitchenOrderRepository) -> None:
        self._repo = repo

    def execute(self, *, actor: KitchenActor) -> list[OrderDetailDTO]:
        if actor.canteen_id is None:
            raise ForbiddenDomainException("Actor is not assigned to a canteen.")
        return self._repo.list_kitchen_queue(
            tenant_id=actor.tenant_id,
            canteen_id=actor.canteen_id,
        )


@dataclass(frozen=True)
class TransitionKitchenOrderCommand:
    order_id: UUID
    target_status: str
    actor: KitchenActor
    reason: str | None = None


class TransitionKitchenOrder:
    """
    Staff transition use case covering:
      PLACED -> ACCEPTED | REJECTED
      ACCEPTED -> PREPARING
      PREPARING -> READY
    """

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        repo: KitchenOrderRepository,
        push_gateway: PushNotificationGateway | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._repo = repo
        self._push_gateway = push_gateway
        self._clock = clock or (lambda: datetime.now(UTC))

    def execute(self, cmd: TransitionKitchenOrderCommand) -> OrderDetailDTO:
        now_utc = self._clock()
        if now_utc.tzinfo is None:
            now_utc = now_utc.replace(tzinfo=UTC)

        target = (cmd.target_status or "").strip().upper()

        with self._uow_factory():
            order = self._repo.get_order_for_update(cmd.order_id)
            if order is None:
                raise NotFoundDomainException(
                    "Order not found.", code="ORDER_NOT_FOUND"
                )
            _assert_kitchen_scope(cmd.actor, order.tenant_id, order.canteen_id)

            validate_order_transition(order.status, target, actor_scope="STAFF")

            cleaned_reason = (cmd.reason or "").strip() or None
            if target == "REJECTED":
                self._restore_stock_for_rejected_order(
                    order, cmd.actor.user_id, now_utc
                )

            updated = self._repo.update_order_status(
                order_id=order.id,
                new_status=target,
                accepted_at=now_utc if target == "ACCEPTED" else None,
                preparation_started_at=now_utc if target == "PREPARING" else None,
                ready_at=now_utc if target == "READY" else None,
                cancellation_reason=cleaned_reason if target == "REJECTED" else None,
            )

            title = f"Order #{updated.order_number} {target.title()}"
            if target == "READY":
                msg = f"Your order #{updated.order_number} is ready for pickup!"
            elif target == "REJECTED":
                msg = f"Your order #{updated.order_number} was rejected."
            else:
                msg = f"Your order #{updated.order_number} is now {target}."

            self._repo.create_notification(
                user_id=updated.user_id,
                order_id=updated.id,
                order_number=updated.order_number,
                status=target,
                title=title,
                message=msg,
            )

        if self._push_gateway is not None and target in {
            "ACCEPTED",
            "READY",
            "REJECTED",
        }:
            self._push_gateway.send_order_notification(
                user_id=updated.user_id,
                order_id=updated.id,
                order_number=updated.order_number,
                status=target,
                title=title,
                message=msg,
            )

        return updated

    def _restore_stock_for_rejected_order(
        self, order: OrderDetailDTO, actor_id: UUID, now_utc: datetime
    ) -> None:
        order_items = self._repo.get_order_items_with_products(order.id)
        restore_map: dict[UUID, int] = {}
        for item in order_items:
            if item.inv_product_id is not None:
                restore_map[item.inv_product_id] = (
                    restore_map.get(item.inv_product_id, 0) + item.quantity
                )
        sorted_ids = sorted(restore_map.keys(), key=str)
        if not sorted_ids:
            return
        for prod in self._repo.get_inv_products_for_update(sorted_ids):
            delta = Decimal(restore_map[prod.id])
            new_stock = prod.current_stock + delta
            self._repo.restore_inventory_for_reject(
                tenant_id=order.tenant_id,
                canteen_id=order.canteen_id,
                product_id=prod.id,
                quantity=delta,
                new_stock=new_stock,
                order_id=order.id,
                actor_id=actor_id,
                now_utc=now_utc,
            )
            if prod.current_stock == Decimal(0) and new_stock > Decimal(0):
                self._repo.unmark_menu_items_sold_out_for_product(
                    canteen_id=order.canteen_id,
                    product_id=prod.id,
                    now_utc=now_utc,
                )


@dataclass(frozen=True)
class BroadcastSlotDelayCommand:
    slot_label: str
    delay_minutes: int
    reason: str
    actor: KitchenActor


class BroadcastSlotDelay:
    """Shift target_ready_by_time for active slot orders and log delay broadcast."""

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        repo: KitchenOrderRepository,
        push_gateway: PushNotificationGateway | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._repo = repo
        self._push_gateway = push_gateway

    def execute(self, cmd: BroadcastSlotDelayCommand) -> DelayLogDTO:
        if cmd.actor.canteen_id is None:
            raise ForbiddenDomainException("Actor is not assigned to a canteen.")

        slot_label = (cmd.slot_label or "").strip()
        if not slot_label:
            raise ValidationDomainException(
                "slot_label is required.", code="INVALID_SLOT"
            )

        if (
            isinstance(cmd.delay_minutes, bool)
            or not isinstance(cmd.delay_minutes, int)
            or not (1 <= cmd.delay_minutes <= MAX_DELAY_MINUTES)
        ):
            raise ValidationDomainException(
                f"delay_minutes must be between 1 and {MAX_DELAY_MINUTES}.",
                code="INVALID_DELAY_MINUTES",
            )

        cleaned_reason = (cmd.reason or "").strip()
        if len(cleaned_reason) < MIN_DELAY_REASON_LENGTH:
            raise ValidationDomainException(
                f"reason must be at least {MIN_DELAY_REASON_LENGTH} characters.",
                code="INVALID_DELAY_REASON",
            )

        notifications_to_push: list[tuple[OrderDetailDTO, str, str]] = []

        with self._uow_factory():
            affected = self._repo.get_active_orders_for_slot_update(
                tenant_id=cmd.actor.tenant_id,
                canteen_id=cmd.actor.canteen_id,
                slot_label=slot_label,
            )
            for order in affected:
                if order.target_ready_by_time is not None:
                    shifted = order.target_ready_by_time + timedelta(
                        minutes=cmd.delay_minutes
                    )
                    self._repo.shift_order_target_ready_time(
                        order_id=order.id,
                        new_target_ready_by_time=shifted,
                    )
                title = f"Slot {slot_label} Delayed by {cmd.delay_minutes}m"
                msg = (
                    f"Order #{order.order_number} pickup ({slot_label}) is delayed "
                    f"by {cmd.delay_minutes} minutes: {cleaned_reason}"
                )
                self._repo.create_notification(
                    user_id=order.user_id,
                    order_id=order.id,
                    order_number=order.order_number,
                    status=order.status,
                    title=title,
                    message=msg,
                )
                notifications_to_push.append((order, title, msg))

            delay_log = self._repo.create_delay_log(
                tenant_id=cmd.actor.tenant_id,
                canteen_id=cmd.actor.canteen_id,
                slot_label=slot_label,
                delay_minutes=cmd.delay_minutes,
                reason=cleaned_reason,
                affected_orders_count=len(affected),
                broadcast_by=cmd.actor.user_id,
            )

        if self._push_gateway is not None:
            for order, title, msg in notifications_to_push:
                self._push_gateway.send_order_notification(
                    user_id=order.user_id,
                    order_id=order.id,
                    order_number=order.order_number,
                    status=order.status,
                    title=title,
                    message=msg,
                )

        return delay_log
