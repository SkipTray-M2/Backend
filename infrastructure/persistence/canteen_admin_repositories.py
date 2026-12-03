"""Django ORM repositories for PRD 3B Canteen Administration."""

from __future__ import annotations

import logging
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from application.accounts.provision_staff import StaffMemberRecord
from application.canteens.admin_inventory import (
    InvDailyFoodRecord,
    InvProductRecord,
    InvTransactionRecord,
)
from application.canteens.admin_menu import MenuItemRecord
from application.orders.mark_no_show import StudentStrikeProfile
from application.orders.place_order import OrderDetailDTO
from application.reviews.admin_reviews import AdminReviewRecord
from domain.canteens.scheduling import LunchSlotConfigData
from domain.canteens.tax_rules import ValidatedTaxConfig
from infrastructure.persistence.consumer_order_repositories import (
    DjangoConsumerOrderRepository,
)
from infrastructure.persistence.models import (
    PublicCanteenTaxConfig,
    PublicConsumerMenuItem,
    PublicConsumerOrder,
    PublicInvDailyFood,
    PublicInvProduct,
    PublicInvTransaction,
    PublicItemReview,
    PublicLunchSlotConfig,
    PublicProfile,
    PublicStrikeAudit,
)
from infrastructure.persistence.scheduling_repositories import _to_slot_config_data

logger = logging.getLogger(__name__)


def _to_menu_record(row: PublicConsumerMenuItem) -> MenuItemRecord:
    return MenuItemRecord(
        id=row.id,
        tenant_id=row.tenant_id,
        canteen_id=row.canteen_id,
        name=row.name,
        veg_non_veg=row.veg_non_veg,
        is_sold_out=bool(row.is_sold_out),
        price=Decimal(str(row.price)),
        prep_time_minutes=int(row.prep_time_minutes or 10),
        category=row.category or "Meals",
        gst_rate_percent=(
            Decimal(str(row.gst_rate_percent))
            if row.gst_rate_percent is not None
            else None
        ),
        hsn_code=row.hsn_code or "996331",
        is_special=bool(row.is_special),
        special_tag=row.special_tag,
        special_expires_at=row.special_expires_at,
        inv_product_id=row.inv_product_id,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _to_inv_product(row: PublicInvProduct) -> InvProductRecord:
    return InvProductRecord(
        id=row.id,
        tenant_id=row.tenant_id,
        canteen_id=row.canteen_id,
        product_name=row.product_name,
        category=row.category,
        product_type=row.product_type,
        sku=row.sku,
        purchase_price=(
            Decimal(str(row.purchase_price)) if row.purchase_price is not None else None
        ),
        selling_price=Decimal(str(row.selling_price)),
        current_stock=Decimal(str(row.current_stock or "0")),
        min_stock=Decimal(str(row.min_stock or "0")),
        expiry_date=row.expiry_date,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


class LoggingRealtimeMenuBroadcaster:
    def broadcast_menu_change(
        self, *, canteen_id: UUID, item_id: UUID, event: str
    ) -> None:
        logger.info(
            "Realtime menu change canteen=%s item=%s event=%s",
            canteen_id,
            item_id,
            event,
        )


class DjangoCanteenAdminMenuRepository:
    def list_items(self, *, tenant_id: UUID, canteen_id: UUID) -> list[MenuItemRecord]:
        rows = PublicConsumerMenuItem.objects.filter(
            tenant_id=tenant_id, canteen_id=canteen_id
        ).order_by("name")
        return [_to_menu_record(r) for r in rows]

    def get_item(self, item_id: UUID) -> MenuItemRecord | None:
        row = PublicConsumerMenuItem.objects.filter(id=item_id).first()
        return _to_menu_record(row) if row is not None else None

    def inv_product_exists_in_canteen(
        self, *, product_id: UUID, tenant_id: UUID, canteen_id: UUID
    ) -> bool:
        return PublicInvProduct.objects.filter(
            id=product_id, tenant_id=tenant_id, canteen_id=canteen_id
        ).exists()

    def create_item(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        name: str,
        price: Decimal,
        veg_non_veg: str,
        category: str,
        prep_time_minutes: int,
        gst_rate_percent: Decimal | None,
        hsn_code: str,
        inv_product_id: UUID | None,
        is_sold_out: bool,
    ) -> MenuItemRecord:
        row = PublicConsumerMenuItem.objects.create(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            canteen_id=canteen_id,
            name=name,
            price=price,
            veg_non_veg=veg_non_veg,
            category=category,
            prep_time_minutes=prep_time_minutes,
            gst_rate_percent=gst_rate_percent,
            hsn_code=hsn_code,
            inv_product_id=inv_product_id,
            is_sold_out=is_sold_out,
        )
        return _to_menu_record(row)

    def update_item(
        self,
        *,
        item_id: UUID,
        name: str,
        price: Decimal,
        veg_non_veg: str,
        category: str,
        prep_time_minutes: int,
        gst_rate_percent: Decimal | None,
        hsn_code: str,
        inv_product_id: UUID | None,
        is_sold_out: bool,
        now_utc: datetime,
    ) -> MenuItemRecord:
        PublicConsumerMenuItem.objects.filter(id=item_id).update(
            name=name,
            price=price,
            veg_non_veg=veg_non_veg,
            category=category,
            prep_time_minutes=prep_time_minutes,
            gst_rate_percent=gst_rate_percent,
            hsn_code=hsn_code,
            inv_product_id=inv_product_id,
            is_sold_out=is_sold_out,
            updated_at=now_utc,
        )
        return _to_menu_record(PublicConsumerMenuItem.objects.get(id=item_id))

    def delete_item(self, item_id: UUID) -> None:
        PublicConsumerMenuItem.objects.filter(id=item_id).delete()


class DjangoCanteenInventoryRepository:
    def list_products(
        self, *, tenant_id: UUID, canteen_id: UUID
    ) -> list[InvProductRecord]:
        rows = PublicInvProduct.objects.filter(
            tenant_id=tenant_id, canteen_id=canteen_id
        ).order_by("product_name")
        return [_to_inv_product(r) for r in rows]

    def create_product(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        product_name: str,
        category: str | None,
        product_type: str,
        sku: str | None,
        purchase_price: Decimal | None,
        selling_price: Decimal,
        current_stock: Decimal,
        min_stock: Decimal,
        expiry_date: date | None,
    ) -> InvProductRecord:
        row = PublicInvProduct.objects.create(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            canteen_id=canteen_id,
            product_name=product_name,
            category=category,
            product_type=product_type,
            sku=sku,
            purchase_price=purchase_price,
            selling_price=selling_price,
            current_stock=current_stock,
            min_stock=min_stock,
            expiry_date=expiry_date,
        )
        return _to_inv_product(row)

    def list_ledger(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        product_id: UUID | None,
        page: int,
        limit: int,
    ) -> dict[str, Any]:
        qs = PublicInvTransaction.objects.filter(
            tenant_id=tenant_id, canteen_id=canteen_id
        )
        if product_id is not None:
            qs = qs.filter(product_id=product_id)
        qs = qs.order_by("-created_at")
        total = qs.count()
        offset = (page - 1) * limit
        rows = list(qs[offset : offset + limit])
        return {
            "total": total,
            "page": page,
            "limit": limit,
            "results": [
                {
                    "id": str(r.id),
                    "product_id": str(r.product_id),
                    "transaction_type": r.transaction_type,
                    "quantity": f"{Decimal(str(r.quantity)):.2f}",
                    "notes": r.notes,
                    "created_by": str(r.created_by) if r.created_by else None,
                    "created_at": r.created_at.isoformat() if r.created_at else None,
                }
                for r in rows
            ],
        }

    def get_product_for_update(
        self, *, product_id: UUID, tenant_id: UUID, canteen_id: UUID
    ) -> InvProductRecord | None:
        row = (
            PublicInvProduct.objects.select_for_update()
            .filter(id=product_id, tenant_id=tenant_id, canteen_id=canteen_id)
            .first()
        )
        return _to_inv_product(row) if row is not None else None

    def update_product_stock_and_sync_menu(
        self,
        *,
        product_id: UUID,
        canteen_id: UUID,
        new_stock: Decimal,
        is_sold_out: bool,
        now_utc: datetime,
    ) -> InvProductRecord:
        PublicInvProduct.objects.filter(id=product_id).update(
            current_stock=new_stock, updated_at=now_utc
        )
        PublicConsumerMenuItem.objects.filter(
            canteen_id=canteen_id, inv_product_id=product_id
        ).update(is_sold_out=is_sold_out, updated_at=now_utc)
        return _to_inv_product(PublicInvProduct.objects.get(id=product_id))

    def append_transaction(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        product_id: UUID,
        transaction_type: str,
        quantity: Decimal,
        notes: str | None,
        created_by: UUID,
    ) -> InvTransactionRecord:
        row = PublicInvTransaction.objects.create(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            canteen_id=canteen_id,
            product_id=product_id,
            transaction_type=transaction_type,
            quantity=quantity,
            notes=notes,
            created_by=created_by,
        )
        return InvTransactionRecord(
            id=row.id,
            product_id=row.product_id,
            transaction_type=row.transaction_type,
            quantity=Decimal(str(row.quantity)),
            notes=row.notes,
            created_by=row.created_by,
            created_at=row.created_at,
        )

    def product_exists_in_canteen(
        self, *, product_id: UUID, tenant_id: UUID, canteen_id: UUID
    ) -> bool:
        return PublicInvProduct.objects.filter(
            id=product_id, tenant_id=tenant_id, canteen_id=canteen_id
        ).exists()

    def upsert_daily_food(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        product_id: UUID,
        record_date: date,
        opening_quantity: Decimal,
        sold_quantity: Decimal,
        wasted_quantity: Decimal,
        created_by: UUID,
        now_utc: datetime,
    ) -> InvDailyFoodRecord:
        existing = PublicInvDailyFood.objects.filter(
            product_id=product_id, record_date=record_date
        ).first()
        if existing is not None:
            PublicInvDailyFood.objects.filter(id=existing.id).update(
                opening_quantity=opening_quantity,
                sold_quantity=sold_quantity,
                wasted_quantity=wasted_quantity,
                updated_at=now_utc,
            )
            row = PublicInvDailyFood.objects.get(id=existing.id)
        else:
            row = PublicInvDailyFood.objects.create(
                id=uuid.uuid4(),
                tenant_id=tenant_id,
                canteen_id=canteen_id,
                product_id=product_id,
                record_date=record_date,
                opening_quantity=opening_quantity,
                sold_quantity=sold_quantity,
                wasted_quantity=wasted_quantity,
                created_by=created_by,
            )
        return InvDailyFoodRecord(
            id=row.id,
            product_id=row.product_id,
            record_date=row.record_date,
            opening_quantity=Decimal(str(row.opening_quantity)),
            sold_quantity=Decimal(str(row.sold_quantity)),
            wasted_quantity=Decimal(str(row.wasted_quantity)),
            updated_at=row.updated_at,
        )


class DjangoCanteenConfigRepository:
    def get_schedule(self, *, canteen_id: UUID) -> LunchSlotConfigData:
        row = PublicLunchSlotConfig.objects.filter(canteen_id=canteen_id).first()
        return _to_slot_config_data(row) if row is not None else LunchSlotConfigData()

    def upsert_schedule(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        config: LunchSlotConfigData,
        now_utc: datetime,
    ) -> LunchSlotConfigData:
        fields = {
            "tenant_id": tenant_id,
            "service_start_time": config.service_start_time,
            "service_end_time": config.service_end_time,
            "slot_duration_minutes": config.slot_duration_minutes,
            "min_notice_minutes": config.min_notice_minutes,
            "is_lunch_enabled": config.is_lunch_enabled,
            "is_sunday_closed": config.is_sunday_closed,
            "disabled_slots": list(config.disabled_slots),
            "slot_capacities": dict(config.slot_capacities or {}),
            "custom_slots": list(config.custom_slots),
            "default_prep_time_minutes": config.default_prep_time_minutes,
            "max_concurrent_orders": config.max_concurrent_orders,
            "order_cutoff_minutes": config.order_cutoff_minutes,
            "slot_mode": config.slot_mode,
            "updated_at": now_utc,
        }
        existing = PublicLunchSlotConfig.objects.filter(canteen_id=canteen_id).first()
        if existing is not None:
            PublicLunchSlotConfig.objects.filter(id=existing.id).update(**fields)
            row = PublicLunchSlotConfig.objects.get(id=existing.id)
        else:
            row = PublicLunchSlotConfig.objects.create(
                id=uuid.uuid4(), canteen_id=canteen_id, **fields
            )
        return _to_slot_config_data(row)

    def get_tax_config(self, *, canteen_id: UUID) -> ValidatedTaxConfig:
        row = PublicCanteenTaxConfig.objects.filter(canteen_id=canteen_id).first()
        if row is None:
            return ValidatedTaxConfig(
                gst_rate_percent=Decimal("5.00"),
                is_tax_inclusive=True,
                gstin=None,
            )
        return ValidatedTaxConfig(
            gst_rate_percent=Decimal(str(row.gst_rate_percent)),
            is_tax_inclusive=bool(row.is_tax_inclusive),
            gstin=row.gstin,
        )

    def upsert_tax_config(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        config: ValidatedTaxConfig,
        now_utc: datetime,
    ) -> ValidatedTaxConfig:
        existing = PublicCanteenTaxConfig.objects.filter(canteen_id=canteen_id).first()
        if existing is not None:
            PublicCanteenTaxConfig.objects.filter(id=existing.id).update(
                tenant_id=tenant_id,
                gst_rate_percent=config.gst_rate_percent,
                is_tax_inclusive=config.is_tax_inclusive,
                gstin=config.gstin,
                updated_at=now_utc,
            )
        else:
            PublicCanteenTaxConfig.objects.create(
                id=uuid.uuid4(),
                tenant_id=tenant_id,
                canteen_id=canteen_id,
                gst_rate_percent=config.gst_rate_percent,
                is_tax_inclusive=config.is_tax_inclusive,
                gstin=config.gstin,
                updated_at=now_utc,
            )
        return config


class DjangoCanteenStaffRepository:
    def list_staff(
        self, *, tenant_id: UUID, canteen_id: UUID
    ) -> list[StaffMemberRecord]:
        rows = PublicProfile.objects.filter(
            tenant_id=tenant_id, canteen_id=canteen_id, role="STAFF"
        ).order_by("name")
        return [
            StaffMemberRecord(
                id=r.id,
                name=r.name,
                id_number=r.id_number,
                role=r.role,
                canteen_id=r.canteen_id,
                must_change_password=bool(r.must_change_password),
            )
            for r in rows
        ]

    def create_staff_profile(
        self,
        *,
        user_id: UUID,
        name: str,
        id_number: str | None,
        tenant_id: UUID,
        canteen_id: UUID,
    ) -> StaffMemberRecord:
        row = PublicProfile.objects.create(
            id=user_id,
            name=name,
            id_number=id_number,
            role="STAFF",
            tenant_id=tenant_id,
            canteen_id=canteen_id,
            must_change_password=True,
        )
        return StaffMemberRecord(
            id=row.id,
            name=row.name,
            id_number=row.id_number,
            role=row.role,
            canteen_id=row.canteen_id,
            must_change_password=bool(row.must_change_password),
        )


class DjangoAdminReviewRepository:
    def list_canteen_reviews(
        self, *, tenant_id: UUID, canteen_id: UUID, unanswered_only: bool
    ) -> list[AdminReviewRecord]:
        canteen_item_ids = list(
            PublicConsumerMenuItem.objects.filter(
                tenant_id=tenant_id, canteen_id=canteen_id
            ).values_list("id", flat=True)
        )
        if not canteen_item_ids:
            return []
        qs = PublicItemReview.objects.filter(
            tenant_id=tenant_id, menu_item_id__in=canteen_item_ids
        )
        if unanswered_only:
            qs = qs.filter(admin_reply__isnull=True)
        rows = list(qs.order_by("-created_at"))
        return [
            AdminReviewRecord(
                id=r.id,
                tenant_id=r.tenant_id,
                canteen_id=canteen_id,
                order_id=r.order_id,
                menu_item_id=r.menu_item_id,
                user_id=r.user_id,
                rating=r.rating,
                feedback_text=r.feedback_text,
                admin_reply=r.admin_reply,
                created_at=r.created_at,
            )
            for r in rows
        ]

    def get_review_for_update(self, review_id: UUID) -> AdminReviewRecord | None:
        row = PublicItemReview.objects.select_for_update().filter(id=review_id).first()
        if row is None:
            return None
        item = PublicConsumerMenuItem.objects.filter(id=row.menu_item_id).first()
        if item is None:
            return None
        return AdminReviewRecord(
            id=row.id,
            tenant_id=row.tenant_id,
            canteen_id=item.canteen_id,
            order_id=row.order_id,
            menu_item_id=row.menu_item_id,
            user_id=row.user_id,
            rating=row.rating,
            feedback_text=row.feedback_text,
            admin_reply=row.admin_reply,
            created_at=row.created_at,
        )

    def save_admin_reply(
        self, *, review_id: UUID, admin_reply: str
    ) -> AdminReviewRecord:
        PublicItemReview.objects.filter(id=review_id).update(admin_reply=admin_reply)
        row = PublicItemReview.objects.get(id=review_id)
        item = PublicConsumerMenuItem.objects.get(id=row.menu_item_id)
        return AdminReviewRecord(
            id=row.id,
            tenant_id=row.tenant_id,
            canteen_id=item.canteen_id,
            order_id=row.order_id,
            menu_item_id=row.menu_item_id,
            user_id=row.user_id,
            rating=row.rating,
            feedback_text=row.feedback_text,
            admin_reply=row.admin_reply,
            created_at=row.created_at,
        )


class DjangoNoShowRepository:
    def __init__(self) -> None:
        self._consumer_repo = DjangoConsumerOrderRepository()

    def get_order_for_update(self, order_id: UUID) -> OrderDetailDTO | None:
        return self._consumer_repo.get_order_for_update(order_id)

    def get_student_profile_for_update(
        self, student_id: UUID
    ) -> StudentStrikeProfile | None:
        row = PublicProfile.objects.select_for_update().filter(id=student_id).first()
        if row is None:
            return None
        return StudentStrikeProfile(
            id=row.id,
            strike_count=int(row.strike_count or 0),
            suspended_until=row.suspended_until,
        )

    def mark_order_no_show(self, order_id: UUID) -> None:
        PublicConsumerOrder.objects.filter(id=order_id).update(status="NO_SHOW")

    def update_student_strikes(
        self,
        *,
        student_id: UUID,
        strike_count: int,
        suspended_until: datetime | None,
    ) -> None:
        PublicProfile.objects.filter(id=student_id).update(
            strike_count=strike_count,
            suspended_until=suspended_until,
        )

    def insert_strike_audit(
        self,
        *,
        tenant_id: UUID,
        actor_id: UUID,
        student_id: UUID,
        order_id: UUID,
        strikes_before: int,
        strikes_after: int,
        suspended_until_after: datetime | None,
        created_at: datetime,
    ) -> None:
        PublicStrikeAudit.objects.create(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            actor_id=actor_id,
            student_id=student_id,
            order_id=order_id,
            action="NO_SHOW_STRIKE",
            strikes_before=strikes_before,
            strikes_after=strikes_after,
            suspended_until_after=suspended_until_after,
            created_at=created_at,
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
