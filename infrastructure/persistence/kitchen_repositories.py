"""Django ORM repository for PRD 2B Staff Kitchen Queue, Transitions, and Delay Broadcast."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from application.orders.consumer_orders import CancelableOrderItem
from application.orders.kitchen_queue import DelayLogDTO
from application.orders.place_order import LockedInvProduct, OrderDetailDTO
from domain.orders.state_machine import NON_TERMINAL_ORDER_STATUSES
from infrastructure.persistence.consumer_order_repositories import (
    DjangoConsumerOrderRepository,
    _to_order_dto,
)
from infrastructure.persistence.models import (
    PublicConsumerOrder,
    PublicInvProduct,
    PublicInvTransaction,
    PublicOrderDelayLog,
    PublicOrderItem,
)


class DjangoKitchenOrderRepository:
    def __init__(self) -> None:
        self._consumer_repo = DjangoConsumerOrderRepository()

    def list_kitchen_queue(
        self, *, tenant_id: UUID, canteen_id: UUID
    ) -> list[OrderDetailDTO]:
        orders = list(
            PublicConsumerOrder.objects.filter(
                tenant_id=tenant_id,
                canteen_id=canteen_id,
                status__in=NON_TERMINAL_ORDER_STATUSES,
            ).order_by("target_ready_by_time", "created_at")
        )
        if not orders:
            return []
        order_ids = [o.id for o in orders]
        items_by_order: dict[UUID, list[PublicOrderItem]] = {
            oid: [] for oid in order_ids
        }
        for it in PublicOrderItem.objects.filter(order_id__in=order_ids):
            items_by_order[it.order_id].append(it)
        return [_to_order_dto(o, items_by_order[o.id]) for o in orders]

    def get_order_for_update(self, order_id: UUID) -> OrderDetailDTO | None:
        return self._consumer_repo.get_order_for_update(order_id)

    def update_order_status(
        self,
        *,
        order_id: UUID,
        new_status: str,
        accepted_at: datetime | None = None,
        preparation_started_at: datetime | None = None,
        ready_at: datetime | None = None,
        cancellation_reason: str | None = None,
    ) -> OrderDetailDTO:
        fields: dict[str, Any] = {"status": new_status}
        if accepted_at is not None:
            fields["accepted_at"] = accepted_at
        if preparation_started_at is not None:
            fields["preparation_started_at"] = preparation_started_at
        if ready_at is not None:
            fields["ready_at"] = ready_at
        if cancellation_reason is not None:
            fields["cancellation_reason"] = cancellation_reason
        PublicConsumerOrder.objects.filter(id=order_id).update(**fields)
        order = PublicConsumerOrder.objects.get(id=order_id)
        return _to_order_dto(
            order, list(PublicOrderItem.objects.filter(order_id=order.id))
        )

    def get_order_items_with_products(
        self, order_id: UUID
    ) -> list[CancelableOrderItem]:
        return self._consumer_repo.get_order_items_with_products(order_id)

    def get_inv_products_for_update(
        self, product_ids_asc: list[UUID]
    ) -> list[LockedInvProduct]:
        return self._consumer_repo.get_inv_products_for_update(product_ids_asc)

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
    ) -> None:
        PublicInvProduct.objects.filter(id=product_id).update(
            current_stock=new_stock,
            updated_at=now_utc,
        )
        PublicInvTransaction.objects.create(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            canteen_id=canteen_id,
            product_id=product_id,
            transaction_type="ADJUSTMENT",
            quantity=quantity,
            reference_id=order_id,
            notes="Order rejection stock restoration",
            created_by=actor_id,
        )

    def unmark_menu_items_sold_out_for_product(
        self, *, canteen_id: UUID, product_id: UUID, now_utc: datetime
    ) -> None:
        self._consumer_repo.unmark_menu_items_sold_out_for_product(
            canteen_id=canteen_id, product_id=product_id, now_utc=now_utc
        )

    def get_active_orders_for_slot_update(
        self, *, tenant_id: UUID, canteen_id: UUID, slot_label: str
    ) -> list[OrderDetailDTO]:
        orders = list(
            PublicConsumerOrder.objects.select_for_update()
            .filter(
                tenant_id=tenant_id,
                canteen_id=canteen_id,
                pickup_time=slot_label,
                status__in=("PLACED", "ACCEPTED", "PREPARING"),
            )
            .order_by("id")
        )
        return [_to_order_dto(o, []) for o in orders]

    def shift_order_target_ready_time(
        self, *, order_id: UUID, new_target_ready_by_time: datetime
    ) -> None:
        PublicConsumerOrder.objects.filter(id=order_id).update(
            target_ready_by_time=new_target_ready_by_time
        )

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
    ) -> DelayLogDTO:
        row = PublicOrderDelayLog.objects.create(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            canteen_id=canteen_id,
            slot_label=slot_label,
            delay_minutes=delay_minutes,
            reason=reason,
            affected_orders_count=affected_orders_count,
            broadcast_by=broadcast_by,
        )
        return DelayLogDTO(
            id=row.id,
            canteen_id=row.canteen_id,
            slot_label=row.slot_label,
            delay_minutes=row.delay_minutes,
            reason=row.reason,
            affected_orders_count=row.affected_orders_count,
            created_at=row.created_at,
        )

    def create_notification(
        self,
        *,
        user_id: UUID,
        order_id: UUID,
        order_number: int,
        status: str,
        title: str,
        message: str,
    ) -> None:
        self._consumer_repo.create_notification(
            user_id=user_id,
            order_id=order_id,
            order_number=order_number,
            status=status,
            title=title,
            message=message,
        )
