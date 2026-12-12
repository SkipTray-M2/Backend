"""Canteen Admin order status transition use case (PRD 3B — Dev 3)."""

from __future__ import annotations

from datetime import datetime, timezone
import logging
from typing import Any, Callable
from uuid import UUID

from application.common.uow import UnitOfWork
from application.notifications.dispatch_push import DispatchOrderNotification
from application.ports import (
    InventoryRepository,
    MenuRepository,
    OrderRepository,
)
from domain.canteens.entities import apply_stock_movement
from domain.common.exceptions import (
    ForbiddenDomainException,
    NotFoundDomainException,
    ValidationDomainException,
)
from domain.orders.state_machine import validate_admin_status_transition

logger = logging.getLogger(__name__)

_STATUS_NOTIFICATIONS: dict[str, tuple[str, str]] = {
    "ACCEPTED": (
        "Order #{order_number} Accepted",
        "Your order #{order_number} has been accepted by the canteen.",
    ),
    "PREPARING": (
        "Order #{order_number} Preparing",
        "Your order #{order_number} is now being prepared.",
    ),
    "READY": (
        "Order #{order_number} Ready for Pickup",
        "Your order #{order_number} is ready for collection.",
    ),
    "REJECTED": (
        "Order #{order_number} Rejected",
        "Your order #{order_number} was rejected: {reason}",
    ),
}


class TransitionOrderStatusUseCase:
    """Atomically transition an order through valid canteen-admin statuses."""

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        order_repo: OrderRepository,
        menu_repo: MenuRepository,
        inventory_repo: InventoryRepository,
        dispatch_notification: DispatchOrderNotification,
        refund_use_case: Any | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._order_repo = order_repo
        self._menu_repo = menu_repo
        self._inventory_repo = inventory_repo
        self._dispatch_notification = dispatch_notification
        self._refund_use_case = refund_use_case

    def execute(
        self,
        *,
        tenant_id: UUID,
        actor_canteen_id: UUID | None,
        order_id: UUID,
        target_status: str,
        cancellation_reason: str | None = None,
        actor_id: UUID | None = None,
        now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        if actor_canteen_id is None:
            raise ForbiddenDomainException("Actor is not assigned to a canteen.")

        normalized_target = (target_status or "").strip().upper()
        if not normalized_target:
            raise ValidationDomainException("target_status is required.", code="INVALID_ORDER_STATUS")

        current_utc = now_utc or datetime.now(timezone.utc)
        cleaned_reason: str | None = None
        refund_intent: dict[str, Any] | None = None

        with self._uow_factory():
            order = self._order_repo.get_order_by_id(order_id, for_update=True)
            if order is None or order["tenant_id"] != tenant_id:
                raise NotFoundDomainException("Order not found.", code="ORDER_NOT_FOUND")
            if order["canteen_id"] != actor_canteen_id:
                raise ForbiddenDomainException("Cannot transition status for another canteen's order.")

            validate_admin_status_transition(order["status"], normalized_target)

            if normalized_target == "REJECTED":
                if actor_id is None:
                    raise ForbiddenDomainException(
                        "Authenticated actor_id is required to reject an order."
                    )
                cleaned_reason = (cancellation_reason or "").strip()
                if not cleaned_reason:
                    raise ValidationDomainException(
                        "A non-empty cancellation_reason is required when rejecting an order.",
                        code="MISSING_CANCELLATION_REASON",
                    )
                self._restore_inventory_for_order(
                    order=order,
                    tenant_id=tenant_id,
                    canteen_id=actor_canteen_id,
                    actor_id=actor_id,
                )
                if self._refund_use_case is not None:
                    refund_intent = self._refund_use_case.mark_refund_required_for_order(
                        order=order,
                    )

            updated_order = self._order_repo.update_order_status(
                order_id=order_id,
                status=normalized_target,
                cancellation_reason=cleaned_reason if normalized_target == "REJECTED" else None,
                accepted_at=current_utc if normalized_target == "ACCEPTED" else None,
                preparation_started_at=current_utc if normalized_target == "PREPARING" else None,
                ready_at=current_utc if normalized_target == "READY" else None,
            )

        if (
            normalized_target == "REJECTED"
            and refund_intent is not None
            and self._refund_use_case is not None
        ):
            self._refund_use_case.initiate_and_reconcile_refund(
                intent_id=refund_intent["id"],
                order_id=order_id,
                reason=cleaned_reason or "order_rejected",
                now_utc=current_utc,
            )

        title_tpl, msg_tpl = _STATUS_NOTIFICATIONS[normalized_target]
        order_num = order.get("order_number")
        title = title_tpl.format(order_number=order_num)
        message = msg_tpl.format(order_number=order_num, reason=cleaned_reason or "")
        try:
            self._dispatch_notification.execute(
                user_id=order["user_id"],
                order_id=order_id,
                order_number=order_num,
                status=normalized_target,
                title=title,
                message=message,
                data={"order_id": str(order_id), "status": normalized_target},
            )
        except Exception as exc:
            logger.warning("Post-commit notification dispatch failed: %s", type(exc).__name__)

        return updated_order

    def _restore_inventory_for_order(
        self,
        *,
        order: dict[str, Any],
        tenant_id: UUID,
        canteen_id: UUID,
        actor_id: UUID,
    ) -> None:
        order_id = order["id"]
        item_ids = sorted({it["menu_item_id"] for it in order.get("items", [])}, key=lambda x: str(x))
        if not item_ids:
            return

        menu_items = {
            m["id"]: m
            for m in self._menu_repo.get_menu_items_by_ids(item_ids, for_update=True)
        }
        restore_by_product: dict[UUID, int] = {}
        for it in order.get("items", []):
            menu_item = menu_items.get(it["menu_item_id"])
            if menu_item is None:
                raise NotFoundDomainException(
                    "Order references a missing menu item.",
                    code="MENU_ITEM_NOT_FOUND",
                )
            if menu_item.get("inv_product_id") is not None:
                pid = menu_item["inv_product_id"]
                restore_by_product[pid] = restore_by_product.get(pid, 0) + int(it["quantity"])

        if not restore_by_product:
            return

        sorted_pids = sorted(restore_by_product.keys(), key=lambda x: str(x))
        products = {
            p["id"]: p
            for p in self._inventory_repo.get_products_by_ids(sorted_pids, for_update=True)
        }
        for pid in sorted_pids:
            prod = products.get(pid)
            if prod is None:
                raise NotFoundDomainException(
                    "Linked inventory product not found.",
                    code="PRODUCT_NOT_FOUND",
                )
            if prod.get("tenant_id") != tenant_id or prod.get("canteen_id") != canteen_id:
                raise ForbiddenDomainException(
                    "Inventory product does not belong to actor's tenant or canteen."
                )
            qty_restore = restore_by_product[pid]
            _, new_stock = apply_stock_movement(
                current_stock=int(prod["current_stock"]),
                transaction_type="STOCK_IN",
                quantity=qty_restore,
            )
            self._inventory_repo.update_product_stock(product_id=pid, new_stock=new_stock)
            self._inventory_repo.append_transaction(
                tenant_id=tenant_id,
                canteen_id=canteen_id,
                product_id=pid,
                transaction_type="ADJUSTMENT",
                quantity=qty_restore,
                notes=f"Restored on order {order_id} rejection",
                created_by=actor_id,
            )
            if new_stock > 0:
                self._menu_repo.sync_sold_out_for_product(product_id=pid, is_sold_out=False)
