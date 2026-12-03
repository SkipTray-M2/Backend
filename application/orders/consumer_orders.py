"""Application use cases for listing consumer active orders and cancelling PLACED orders."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from application.common.uow import UnitOfWork
from application.orders.place_order import LockedInvProduct, OrderDetailDTO
from domain.common.exceptions import ForbiddenDomainException, NotFoundDomainException
from domain.orders.state_machine import validate_order_transition


@dataclass(frozen=True)
class CancelableOrderItem:
    menu_item_id: UUID
    quantity: int
    inv_product_id: UUID | None


class ConsumerOrderLifecycleRepository(Protocol):
    def list_active_orders_for_user(
        self, *, user_id: UUID, tenant_id: UUID
    ) -> list[OrderDetailDTO]: ...

    def get_order_for_update(self, order_id: UUID) -> OrderDetailDTO | None: ...

    def get_order_items_with_products(
        self, order_id: UUID
    ) -> list[CancelableOrderItem]: ...

    def get_inv_products_for_update(
        self, product_ids_asc: list[UUID]
    ) -> list[LockedInvProduct]: ...

    def mark_order_cancelled(
        self, *, order_id: UUID, cancellation_reason: str | None
    ) -> OrderDetailDTO: ...

    def restore_inventory_for_cancel(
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


class GetActiveOrders:
    """Return consumer's non-terminal orders (PLACED, ACCEPTED, PREPARING, READY)."""

    def __init__(self, repo: ConsumerOrderLifecycleRepository) -> None:
        self._repo = repo

    def execute(self, *, user_id: UUID, tenant_id: UUID) -> list[OrderDetailDTO]:
        return self._repo.list_active_orders_for_user(
            user_id=user_id, tenant_id=tenant_id
        )


@dataclass(frozen=True)
class CancelOrderCommand:
    order_id: UUID
    user_id: UUID
    tenant_id: UUID
    cancellation_reason: str | None = None


class CancelOrder:
    """Cancel a PLACED consumer order and restore linked inventory stock."""

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        repo: ConsumerOrderLifecycleRepository,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._repo = repo
        self._clock = clock or (lambda: datetime.now(UTC))

    def execute(self, cmd: CancelOrderCommand) -> OrderDetailDTO:
        now_utc = self._clock()
        if now_utc.tzinfo is None:
            now_utc = now_utc.replace(tzinfo=UTC)

        with self._uow_factory():
            order = self._repo.get_order_for_update(cmd.order_id)
            if order is None:
                raise NotFoundDomainException(
                    "Order not found.", code="ORDER_NOT_FOUND"
                )
            if order.user_id != cmd.user_id or order.tenant_id != cmd.tenant_id:
                raise ForbiddenDomainException(
                    "You cannot cancel another user's order."
                )

            validate_order_transition(order.status, "CANCELLED", actor_scope="CONSUMER")

            order_items = self._repo.get_order_items_with_products(order.id)
            restore_qty_by_product: dict[UUID, int] = {}
            for item in order_items:
                if item.inv_product_id is not None:
                    restore_qty_by_product[item.inv_product_id] = (
                        restore_qty_by_product.get(item.inv_product_id, 0)
                        + item.quantity
                    )

            sorted_prod_ids = sorted(restore_qty_by_product.keys(), key=str)
            if sorted_prod_ids:
                locked_prods = self._repo.get_inv_products_for_update(sorted_prod_ids)
                for prod in locked_prods:
                    delta = Decimal(restore_qty_by_product[prod.id])
                    new_stock = prod.current_stock + delta
                    self._repo.restore_inventory_for_cancel(
                        tenant_id=order.tenant_id,
                        canteen_id=order.canteen_id,
                        product_id=prod.id,
                        quantity=delta,
                        new_stock=new_stock,
                        order_id=order.id,
                        actor_id=cmd.user_id,
                        now_utc=now_utc,
                    )
                    if prod.current_stock == Decimal(0) and new_stock > Decimal(0):
                        self._repo.unmark_menu_items_sold_out_for_product(
                            canteen_id=order.canteen_id,
                            product_id=prod.id,
                            now_utc=now_utc,
                        )

            cleaned_reason = (cmd.cancellation_reason or "").strip() or None
            cancelled = self._repo.mark_order_cancelled(
                order_id=order.id,
                cancellation_reason=cleaned_reason,
            )
            self._repo.create_notification(
                user_id=cmd.user_id,
                order_id=order.id,
                order_number=order.order_number,
                status="CANCELLED",
                title=f"Order #{order.order_number} Cancelled",
                message=f"Your order #{order.order_number} has been cancelled.",
            )
            return cancelled
