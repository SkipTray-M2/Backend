"""Django ORM repository implementations for PRD 3B Canteen Administration."""

from __future__ import annotations

from typing import Any
from uuid import UUID
import uuid

from infrastructure.persistence.models import (
    PublicCanteenOrder,
    PublicCanteenTaxConfig,
    PublicInvDailyFood,
    PublicInvProduct,
    PublicInvTransaction,
    PublicLunchSlotConfig,
    PublicMenuItem,
    PublicProfile,
    PublicReview,
    PublicStrikeAudit,
    PublicUserNotification,
)


class DjangoCanteenStaffRepository:
    """Staff profile persistence for Canteen Admin."""

    def list_staff(self, *, tenant_id: UUID, canteen_id: UUID) -> list[PublicProfile]:
        return list(
            PublicProfile.objects.filter(
                tenant_id=tenant_id,
                canteen_id=canteen_id,
                role="STAFF",
            ).order_by("name")
        )

    def create_staff_profile(
        self,
        *,
        user_id: UUID,
        name: str,
        tenant_id: UUID,
        canteen_id: UUID,
    ) -> PublicProfile:
        return PublicProfile.objects.create(
            id=user_id,
            name=name,
            role="STAFF",
            tenant_id=tenant_id,
            canteen_id=canteen_id,
            must_change_password=True,
        )


class DjangoCanteenMenuRepository:
    """Menu item persistence for Canteen Admin."""

    def list_items(self, *, tenant_id: UUID, canteen_id: UUID) -> list[PublicMenuItem]:
        return list(
            PublicMenuItem.objects.filter(
                tenant_id=tenant_id,
                canteen_id=canteen_id,
            ).order_by("category", "name")
        )

    def get_item(self, *, item_id: UUID, tenant_id: UUID, canteen_id: UUID) -> PublicMenuItem | None:
        return PublicMenuItem.objects.filter(
            id=item_id,
            tenant_id=tenant_id,
            canteen_id=canteen_id,
        ).first()

    def item_exists(self, *, item_id: UUID, tenant_id: UUID, canteen_id: UUID) -> bool:
        return PublicMenuItem.objects.filter(
            id=item_id,
            tenant_id=tenant_id,
            canteen_id=canteen_id,
        ).exists()

    def create_item(self, *, tenant_id: UUID, canteen_id: UUID, data: dict[str, Any]) -> PublicMenuItem:
        return PublicMenuItem.objects.create(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            canteen_id=canteen_id,
            **data,
        )

    def update_item(self, item: PublicMenuItem, data: dict[str, Any]) -> PublicMenuItem:
        for field, value in data.items():
            setattr(item, field, value)
        item.save()
        return item

    def delete_item(self, *, item_id: UUID, tenant_id: UUID, canteen_id: UUID) -> int:
        deleted, _ = PublicMenuItem.objects.filter(
            id=item_id,
            tenant_id=tenant_id,
            canteen_id=canteen_id,
        ).delete()
        return deleted

    def sync_sold_out_by_product(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        inv_product_id: UUID,
        is_sold_out: bool,
    ) -> int:
        return PublicMenuItem.objects.filter(
            tenant_id=tenant_id,
            canteen_id=canteen_id,
            inv_product_id=inv_product_id,
        ).update(is_sold_out=is_sold_out)


class DjangoCanteenInventoryRepository:
    """Inventory products, stock ledger, and daily fresh food persistence."""

    def list_products(self, *, tenant_id: UUID, canteen_id: UUID) -> list[PublicInvProduct]:
        return list(
            PublicInvProduct.objects.filter(
                tenant_id=tenant_id,
                canteen_id=canteen_id,
            ).order_by("name")
        )

    def get_product(
        self,
        *,
        product_id: UUID,
        tenant_id: UUID,
        canteen_id: UUID,
        for_update: bool = False,
    ) -> PublicInvProduct | None:
        qs = PublicInvProduct.objects.filter(
            id=product_id,
            tenant_id=tenant_id,
            canteen_id=canteen_id,
        )
        if for_update:
            qs = qs.select_for_update()
        return qs.first()

    def create_product(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        name: str,
        unit: str,
        current_stock: Any,
        reorder_level: Any,
    ) -> PublicInvProduct:
        return PublicInvProduct.objects.create(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            canteen_id=canteen_id,
            name=name,
            unit=unit,
            current_stock=current_stock,
            reorder_level=reorder_level,
        )

    def update_product_stock(self, product: PublicInvProduct, *, current_stock: Any) -> PublicInvProduct:
        product.current_stock = current_stock
        product.save(update_fields=["current_stock", "updated_at"])
        return product

    def list_transactions(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        product_id: UUID | None = None,
    ) -> list[PublicInvTransaction]:
        qs = PublicInvTransaction.objects.filter(
            tenant_id=tenant_id,
            canteen_id=canteen_id,
        )
        if product_id is not None:
            qs = qs.filter(product_id=product_id)
        return list(qs.order_by("-created_at"))

    def create_transaction(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        product_id: UUID,
        actor_id: UUID,
        movement_type: str,
        quantity_delta: Any,
        resulting_stock: Any,
        reason: str,
    ) -> PublicInvTransaction:
        return PublicInvTransaction.objects.create(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            canteen_id=canteen_id,
            product_id=product_id,
            actor_id=actor_id,
            movement_type=movement_type,
            quantity_delta=quantity_delta,
            resulting_stock=resulting_stock,
            reason=reason,
        )

    def upsert_daily_food(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        item_id: UUID,
        record_date: Any,
        prepared_qty: int,
        leftover_qty: int,
        notes: str,
        updated_by: UUID,
    ) -> PublicInvDailyFood:
        existing = (
            PublicInvDailyFood.objects.select_for_update()
            .filter(
                tenant_id=tenant_id,
                canteen_id=canteen_id,
                item_id=item_id,
                record_date=record_date,
            )
            .first()
        )
        if existing is None:
            return PublicInvDailyFood.objects.create(
                id=uuid.uuid4(),
                tenant_id=tenant_id,
                canteen_id=canteen_id,
                item_id=item_id,
                record_date=record_date,
                prepared_qty=prepared_qty,
                leftover_qty=leftover_qty,
                notes=notes,
                updated_by=updated_by,
            )

        existing.prepared_qty = prepared_qty
        existing.leftover_qty = leftover_qty
        existing.notes = notes
        existing.updated_by = updated_by
        existing.save()
        return existing


class DjangoCanteenConfigRepository:
    """Schedule and tax configuration persistence for Canteen Admin."""

    def get_schedule(self, *, tenant_id: UUID, canteen_id: UUID) -> PublicLunchSlotConfig | None:
        return PublicLunchSlotConfig.objects.filter(
            tenant_id=tenant_id,
            canteen_id=canteen_id,
        ).first()

    def upsert_schedule(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        slot_mode: str,
        timezone: str,
        slots: list[dict[str, Any]],
    ) -> PublicLunchSlotConfig:
        existing = (
            PublicLunchSlotConfig.objects.select_for_update()
            .filter(tenant_id=tenant_id, canteen_id=canteen_id)
            .first()
        )
        if existing is None:
            return PublicLunchSlotConfig.objects.create(
                id=uuid.uuid4(),
                tenant_id=tenant_id,
                canteen_id=canteen_id,
                slot_mode=slot_mode,
                timezone=timezone,
                slots=slots,
            )
        existing.slot_mode = slot_mode
        existing.timezone = timezone
        existing.slots = slots
        existing.save()
        return existing

    def get_tax_config(self, *, tenant_id: UUID, canteen_id: UUID) -> PublicCanteenTaxConfig | None:
        return PublicCanteenTaxConfig.objects.filter(
            tenant_id=tenant_id,
            canteen_id=canteen_id,
        ).first()

    def upsert_tax_config(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        gst_rate_percent: Any,
        gstin: str,
        is_tax_inclusive: bool,
    ) -> PublicCanteenTaxConfig:
        existing = (
            PublicCanteenTaxConfig.objects.select_for_update()
            .filter(tenant_id=tenant_id, canteen_id=canteen_id)
            .first()
        )
        if existing is None:
            return PublicCanteenTaxConfig.objects.create(
                id=uuid.uuid4(),
                tenant_id=tenant_id,
                canteen_id=canteen_id,
                gst_rate_percent=gst_rate_percent,
                gstin=gstin,
                is_tax_inclusive=is_tax_inclusive,
            )
        existing.gst_rate_percent = gst_rate_percent
        existing.gstin = gstin
        existing.is_tax_inclusive = is_tax_inclusive
        existing.save()
        return existing


class DjangoCanteenOrderNoShowRepository:
    """No-show order transition, consumer strike, and notification persistence."""

    def get_order_for_update(
        self,
        *,
        order_id: UUID,
        tenant_id: UUID,
        canteen_id: UUID,
    ) -> PublicCanteenOrder | None:
        return (
            PublicCanteenOrder.objects.select_for_update()
            .filter(
                id=order_id,
                tenant_id=tenant_id,
                canteen_id=canteen_id,
            )
            .first()
        )

    def mark_order_no_show(self, order: PublicCanteenOrder) -> PublicCanteenOrder:
        order.status = "NO_SHOW"
        order.save(update_fields=["status"])
        return order

    def get_consumer_for_update(self, *, user_id: UUID, tenant_id: UUID) -> PublicProfile | None:
        return (
            PublicProfile.objects.select_for_update()
            .filter(id=user_id, tenant_id=tenant_id)
            .first()
        )

    def increment_consumer_strike(
        self,
        consumer: PublicProfile,
        *,
        suspended_until: Any | None,
    ) -> PublicProfile:
        consumer.strike_count = (consumer.strike_count or 0) + 1
        if suspended_until is not None:
            consumer.suspended_until = suspended_until
        consumer.save(update_fields=["strike_count", "suspended_until"])
        return consumer

    def record_strike_and_notification(
        self,
        *,
        tenant_id: UUID,
        user_id: UUID,
        order_id: UUID,
        actor_id: UUID,
        strikes_before: int,
        strikes_after: int,
        suspended_until_after: Any | None,
        title: str,
        body: str,
    ) -> None:
        PublicStrikeAudit.objects.create(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            actor_id=actor_id,
            student_id=user_id,
            order_id=order_id,
            action="NO_SHOW_STRIKE",
            strikes_before=strikes_before,
            strikes_after=strikes_after,
            suspended_until_after=suspended_until_after,
        )
        PublicUserNotification.objects.create(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            user_id=user_id,
            order_id=order_id,
            notification_type="NO_SHOW_STRIKE",
            title=title,
            body=body,
        )


class DjangoCanteenReviewRepository:
    """Review listing and single-thread reply persistence."""

    def list_reviews(self, *, tenant_id: UUID, canteen_id: UUID) -> list[PublicReview]:
        return list(
            PublicReview.objects.filter(
                tenant_id=tenant_id,
                canteen_id=canteen_id,
            ).order_by("-created_at")
        )

    def get_review_for_update(
        self,
        *,
        review_id: UUID,
        tenant_id: UUID,
        canteen_id: UUID,
    ) -> PublicReview | None:
        return (
            PublicReview.objects.select_for_update()
            .filter(
                id=review_id,
                tenant_id=tenant_id,
                canteen_id=canteen_id,
            )
            .first()
        )

    def save_reply(
        self,
        review: PublicReview,
        *,
        admin_reply: str,
        replied_by: UUID,
        replied_at: Any,
    ) -> PublicReview:
        review.admin_reply = admin_reply
        review.replied_by = replied_by
        review.replied_at = replied_at
        review.save(update_fields=["admin_reply", "replied_by", "replied_at"])
        return review
