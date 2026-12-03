"""Django ORM repository for PRD 1B consumer order placement, active list, and cancel."""

from __future__ import annotations

import logging
import uuid
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from uuid import UUID

from django.db import connection
from django.db.models import Count

from application.orders.consumer_orders import CancelableOrderItem
from application.orders.place_order import (
    CanteenInfo,
    CanteenTaxInfo,
    ConsumerStrikeState,
    LockedInvProduct,
    LockedMenuItem,
    OrderDetailDTO,
    OrderItemDTO,
)
from domain.canteens.scheduling import IST_TZ, LunchSlotConfigData
from domain.orders.state_machine import NON_TERMINAL_ORDER_STATUSES
from infrastructure.persistence.models import (
    PublicCanteen,
    PublicCanteenTaxConfig,
    PublicConsumerMenuItem,
    PublicConsumerOrder,
    PublicInvProduct,
    PublicInvTransaction,
    PublicLunchSlotConfig,
    PublicOrderItem,
    PublicProfile,
    PublicUserNotification,
)
from infrastructure.persistence.scheduling_repositories import (
    COUNTABLE_SLOT_STATUSES,
    _to_slot_config_data,
)

logger = logging.getLogger(__name__)


def _to_order_dto(
    order: PublicConsumerOrder, items: list[PublicOrderItem]
) -> OrderDetailDTO:
    return OrderDetailDTO(
        id=order.id,
        tenant_id=order.tenant_id,
        canteen_id=order.canteen_id,
        user_id=order.user_id,
        status=order.status,
        order_number=order.order_number,
        pickup_time=order.pickup_time,
        requested_pickup_time=order.requested_pickup_time,
        estimated_prep_duration_minutes=int(
            order.estimated_prep_duration_minutes or 12
        ),
        planned_prep_start_time=order.planned_prep_start_time,
        target_ready_by_time=order.target_ready_by_time,
        is_takeaway=bool(order.is_takeaway),
        total_tax_amount=Decimal(str(order.total_tax_amount or "0.00")),
        created_at=order.created_at,
        items=[
            OrderItemDTO(
                id=it.id,
                menu_item_id=it.menu_item_id,
                quantity=it.quantity,
                unit_price=Decimal(str(it.unit_price or "0.00")),
            )
            for it in items
        ],
    )


class LoggingPushNotificationGateway:
    """Safe default push gateway; swap with Expo/FCM client in production."""

    def send_order_notification(
        self,
        *,
        user_id: UUID,
        order_id: UUID,
        order_number: int,
        status: str,
        title: str,
        message: str,
    ) -> None:
        logger.info(
            "Order notification dispatched user=%s order=%s number=%s status=%s",
            user_id,
            order_id,
            order_number,
            status,
        )


class DjangoConsumerOrderRepository:
    def get_by_idempotency_key(self, idempotency_key: UUID) -> OrderDetailDTO | None:
        order = PublicConsumerOrder.objects.filter(
            idempotency_key=idempotency_key
        ).first()
        if order is None:
            return None
        items = list(PublicOrderItem.objects.filter(order_id=order.id))
        return _to_order_dto(order, items)

    def get_consumer_strike_state(self, user_id: UUID) -> ConsumerStrikeState | None:
        profile = (
            PublicProfile.objects.filter(id=user_id)
            .only("strike_count", "suspended_until")
            .first()
        )
        if profile is None:
            return None
        return ConsumerStrikeState(
            strike_count=int(profile.strike_count or 0),
            suspended_until=profile.suspended_until,
        )

    def get_canteen(self, canteen_id: UUID) -> CanteenInfo | None:
        c = PublicCanteen.objects.filter(id=canteen_id).first()
        if c is None:
            return None
        return CanteenInfo(id=c.id, tenant_id=c.tenant_id, is_active=bool(c.is_active))

    def get_slot_config_for_update(
        self, canteen_id: UUID
    ) -> LunchSlotConfigData | None:
        row = (
            PublicLunchSlotConfig.objects.select_for_update()
            .filter(canteen_id=canteen_id)
            .first()
        )
        return _to_slot_config_data(row) if row is not None else None

    def get_menu_items_for_update(
        self, item_ids_asc: list[UUID]
    ) -> list[LockedMenuItem]:
        rows = (
            PublicConsumerMenuItem.objects.select_for_update()
            .filter(id__in=item_ids_asc)
            .order_by("id")
        )
        return [
            LockedMenuItem(
                id=r.id,
                tenant_id=r.tenant_id,
                canteen_id=r.canteen_id,
                name=r.name,
                price=Decimal(str(r.price)),
                prep_time_minutes=int(r.prep_time_minutes or 10),
                gst_rate_percent=(
                    Decimal(str(r.gst_rate_percent))
                    if r.gst_rate_percent is not None
                    else None
                ),
                is_sold_out=bool(r.is_sold_out),
                inv_product_id=r.inv_product_id,
            )
            for r in rows
        ]

    def get_inv_products_for_update(
        self, product_ids_asc: list[UUID]
    ) -> list[LockedInvProduct]:
        rows = (
            PublicInvProduct.objects.select_for_update()
            .filter(id__in=product_ids_asc)
            .order_by("id")
        )
        return [
            LockedInvProduct(
                id=r.id,
                product_name=r.product_name,
                current_stock=Decimal(str(r.current_stock or "0")),
            )
            for r in rows
        ]

    def get_canteen_tax_config(self, canteen_id: UUID) -> CanteenTaxInfo | None:
        row = PublicCanteenTaxConfig.objects.filter(canteen_id=canteen_id).first()
        if row is None:
            return None
        return CanteenTaxInfo(
            gst_rate_percent=Decimal(str(row.gst_rate_percent)),
            is_tax_inclusive=bool(row.is_tax_inclusive),
        )

    def get_slot_order_counts(
        self, canteen_id: UUID, target_date: date
    ) -> dict[str, int]:
        start_ist = datetime.combine(target_date, time.min, tzinfo=IST_TZ)
        end_ist = start_ist + timedelta(days=1)
        rows = (
            PublicConsumerOrder.objects.filter(
                canteen_id=canteen_id,
                status__in=COUNTABLE_SLOT_STATUSES,
                requested_pickup_time__gte=start_ist,
                requested_pickup_time__lt=end_ist,
            )
            .values("pickup_time")
            .annotate(total=Count("id"))
        )
        return {str(r["pickup_time"]): int(r["total"]) for r in rows}

    def get_global_active_order_count(self, canteen_id: UUID) -> int:
        return PublicConsumerOrder.objects.filter(
            canteen_id=canteen_id,
            status__in=("PLACED", "ACCEPTED", "PREPARING"),
        ).count()

    def next_daily_order_number(self, canteen_id: UUID, seq_date: date) -> int:
        canteen_param = (
            str(canteen_id) if connection.vendor == "postgresql" else canteen_id.hex
        )
        date_param = seq_date.isoformat()
        sql = (
            "INSERT INTO canteen_daily_sequences (canteen_id, seq_date, last_value) "
            "VALUES (%s, %s, 1) "
            "ON CONFLICT (canteen_id, seq_date) "
            "DO UPDATE SET last_value = canteen_daily_sequences.last_value + 1 "
            "RETURNING last_value"
        )
        with connection.cursor() as cursor:
            cursor.execute(sql, [canteen_param, date_param])
            row = cursor.fetchone()
        return int(row[0])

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
            transaction_type="SALE",
            quantity=-quantity,
            reference_id=order_id,
            notes="Order placement stock deduction",
            created_by=actor_id,
        )

    def mark_menu_items_sold_out_for_product(
        self, *, canteen_id: UUID, product_id: UUID, now_utc: datetime
    ) -> None:
        PublicConsumerMenuItem.objects.filter(
            canteen_id=canteen_id,
            inv_product_id=product_id,
        ).update(is_sold_out=True, updated_at=now_utc)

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
    ) -> OrderDetailDTO:
        order = PublicConsumerOrder.objects.create(
            id=order_id,
            tenant_id=tenant_id,
            canteen_id=canteen_id,
            user_id=user_id,
            status="PLACED",
            order_number=order_number,
            pickup_time=pickup_time,
            requested_pickup_time=requested_pickup_time,
            estimated_prep_duration_minutes=estimated_prep_duration_minutes,
            planned_prep_start_time=planned_prep_start_time,
            target_ready_by_time=target_ready_by_time,
            idempotency_key=idempotency_key,
            is_takeaway=is_takeaway,
            total_tax_amount=total_tax_amount,
        )
        created_items = [
            PublicOrderItem.objects.create(
                id=uuid.uuid4(),
                order_id=order.id,
                menu_item_id=menu_item_id,
                quantity=qty,
                unit_price=unit_price,
            )
            for menu_item_id, qty, unit_price in items
        ]
        return _to_order_dto(order, created_items)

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
        PublicUserNotification.objects.create(
            id=f"notif_{uuid.uuid4().hex}",
            user_id=user_id,
            order_id=order_id,
            order_number=order_number,
            status=status,
            title=title,
            message=message,
            read=False,
        )

    def list_active_orders_for_user(
        self, *, user_id: UUID, tenant_id: UUID
    ) -> list[OrderDetailDTO]:
        orders = list(
            PublicConsumerOrder.objects.filter(
                user_id=user_id,
                tenant_id=tenant_id,
                status__in=NON_TERMINAL_ORDER_STATUSES,
            ).order_by("-created_at")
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
        order = (
            PublicConsumerOrder.objects.select_for_update().filter(id=order_id).first()
        )
        if order is None:
            return None
        items = list(PublicOrderItem.objects.filter(order_id=order.id))
        return _to_order_dto(order, items)

    def get_order_items_with_products(
        self, order_id: UUID
    ) -> list[CancelableOrderItem]:
        order_items = list(PublicOrderItem.objects.filter(order_id=order_id))
        if not order_items:
            return []
        menu_ids = [it.menu_item_id for it in order_items]
        product_map = dict(
            PublicConsumerMenuItem.objects.filter(id__in=menu_ids).values_list(
                "id", "inv_product_id"
            )
        )
        return [
            CancelableOrderItem(
                menu_item_id=it.menu_item_id,
                quantity=it.quantity,
                inv_product_id=product_map.get(it.menu_item_id),
            )
            for it in order_items
        ]

    def mark_order_cancelled(
        self, *, order_id: UUID, cancellation_reason: str | None
    ) -> OrderDetailDTO:
        PublicConsumerOrder.objects.filter(id=order_id).update(
            status="CANCELLED",
            cancellation_reason=cancellation_reason,
        )
        order = PublicConsumerOrder.objects.get(id=order_id)
        items = list(PublicOrderItem.objects.filter(order_id=order.id))
        return _to_order_dto(order, items)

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
            notes="Order cancellation stock restoration",
            created_by=actor_id,
        )

    def unmark_menu_items_sold_out_for_product(
        self, *, canteen_id: UUID, product_id: UUID, now_utc: datetime
    ) -> None:
        PublicConsumerMenuItem.objects.filter(
            canteen_id=canteen_id,
            inv_product_id=product_id,
        ).update(is_sold_out=False, updated_at=now_utc)
