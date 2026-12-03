"""Django ORM repositories for PRD 1B Reorder, Request OTP, and Item Reviews."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from application.orders.place_order import OrderDetailDTO
from application.orders.reorder import (
    CurrentMenuItemInfo,
    ReorderSourceData,
    ReorderSourceItem,
)
from application.orders.verify_pickup import OtpChallengeSnapshot
from application.reviews.submit_review import (
    ItemReviewDTO,
    ReviewOrderInfo,
)
from domain.canteens.scheduling import LunchSlotConfigData
from domain.reviews.review_rules import ValidatedReviewInput
from infrastructure.persistence.consumer_order_repositories import (
    DjangoConsumerOrderRepository,
    _to_order_dto,
)
from infrastructure.persistence.models import (
    PublicConsumerMenuItem,
    PublicConsumerOrder,
    PublicItemReview,
    PublicLunchSlotConfig,
    PublicOrderItem,
    PublicOrderOtpChallenge,
    PublicOrderSecurityAuditLog,
    PublicUserFavorite,
)
from infrastructure.persistence.scheduling_repositories import (
    DjangoCanteenSchedulingRepository,
    _to_slot_config_data,
)


class DjangoReorderRepository:
    def __init__(self) -> None:
        self._order_repo = DjangoConsumerOrderRepository()
        self._sched_repo = DjangoCanteenSchedulingRepository()

    def get_order_source(self, order_id: UUID) -> ReorderSourceData | None:
        order = PublicConsumerOrder.objects.filter(id=order_id).first()
        if order is None:
            return None
        items = list(PublicOrderItem.objects.filter(order_id=order.id))
        return ReorderSourceData(
            source_type="ORDER",
            source_id=order.id,
            tenant_id=order.tenant_id,
            user_id=order.user_id,
            canteen_id=order.canteen_id,
            status=order.status,
            favorite_type=None,
            items=[
                ReorderSourceItem(
                    menu_item_id=it.menu_item_id,
                    quantity=it.quantity,
                    previous_unit_price=(
                        Decimal(str(it.unit_price))
                        if it.unit_price is not None
                        else None
                    ),
                )
                for it in items
            ],
        )

    def get_preset_source(self, favorite_id: UUID) -> ReorderSourceData | None:
        fav = PublicUserFavorite.objects.filter(id=favorite_id).first()
        if fav is None:
            return None
        preset_items = fav.preset_items or []
        parsed_items = [
            ReorderSourceItem(
                menu_item_id=UUID(str(entry["menu_item_id"])),
                quantity=int(entry["quantity"]),
                previous_unit_price=None,
            )
            for entry in preset_items
        ]
        return ReorderSourceData(
            source_type="PRESET",
            source_id=fav.id,
            tenant_id=fav.tenant_id,
            user_id=fav.user_id,
            canteen_id=fav.canteen_id,
            status=None,
            favorite_type=fav.favorite_type,
            items=parsed_items,
        )

    def get_current_menu_items(
        self, canteen_id: UUID, item_ids: list[UUID]
    ) -> dict[UUID, CurrentMenuItemInfo]:
        rows = PublicConsumerMenuItem.objects.filter(
            canteen_id=canteen_id, id__in=item_ids
        )
        return {
            r.id: CurrentMenuItemInfo(
                id=r.id,
                name=r.name,
                price=Decimal(str(r.price)),
                prep_time_minutes=int(r.prep_time_minutes or 10),
                is_sold_out=bool(r.is_sold_out),
            )
            for r in rows
        }

    def get_slot_config(self, canteen_id: UUID) -> LunchSlotConfigData | None:
        row = PublicLunchSlotConfig.objects.filter(canteen_id=canteen_id).first()
        return _to_slot_config_data(row) if row is not None else None

    def get_slot_order_counts(
        self, canteen_id: UUID, target_date: date
    ) -> dict[str, int]:
        return self._sched_repo.get_slot_order_counts(canteen_id, target_date)

    def get_global_active_order_count(self, canteen_id: UUID) -> int:
        return self._order_repo.get_global_active_order_count(canteen_id)


class DjangoRequestCollectionOTPRepository:
    def get_order_for_update(self, order_id: UUID) -> OrderDetailDTO | None:
        order = (
            PublicConsumerOrder.objects.select_for_update().filter(id=order_id).first()
        )
        if order is None:
            return None
        return _to_order_dto(
            order, list(PublicOrderItem.objects.filter(order_id=order.id))
        )

    def get_latest_challenge_with_cooldown_for_update(
        self, order_id: UUID
    ) -> tuple[OtpChallengeSnapshot, datetime] | None:
        row = (
            PublicOrderOtpChallenge.objects.select_for_update()
            .filter(order_id=order_id)
            .order_by("-created_at")
            .first()
        )
        if row is None:
            return None
        snapshot = OtpChallengeSnapshot(
            id=row.id,
            order_id=row.order_id,
            otp_hash=row.otp_hash or "",
            status=row.status,
            attempts=row.attempts,
            max_attempts=row.max_attempts,
            expires_at=row.expires_at,
        )
        return snapshot, row.resend_available_at

    def supersede_active_challenges(self, order_id: UUID) -> None:
        PublicOrderOtpChallenge.objects.filter(
            order_id=order_id, status="ACTIVE"
        ).update(status="SUPERSEDED")

    def create_otp_challenge(
        self,
        *,
        order_id: UUID,
        user_id: UUID,
        tenant_id: UUID,
        canteen_id: UUID,
        otp_hash: str,
        expires_at: datetime,
        resend_available_at: datetime,
        max_attempts: int,
    ) -> UUID:
        row = PublicOrderOtpChallenge.objects.create(
            id=uuid.uuid4(),
            order_id=order_id,
            user_id=user_id,
            tenant_id=tenant_id,
            canteen_id=canteen_id,
            otp_hash=otp_hash,
            expires_at=expires_at,
            resend_available_at=resend_available_at,
            attempts=0,
            max_attempts=max_attempts,
            status="ACTIVE",
        )
        return row.id

    def log_security_audit(
        self,
        *,
        order_id: UUID,
        tenant_id: UUID,
        canteen_id: UUID,
        actor_id: UUID,
        action_type: str,
        attempt_count: int,
        ip_address: str | None,
        metadata: dict[str, Any] | None,
        created_at: datetime,
    ) -> None:
        PublicOrderSecurityAuditLog.objects.create(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            canteen_id=canteen_id,
            order_id=order_id,
            actor_id=actor_id,
            action_type=action_type,
            attempt_count=attempt_count,
            ip_address=ip_address,
            metadata=metadata or {},
            created_at=created_at,
        )


class DjangoItemReviewRepository:
    def get_order_for_review(self, order_id: UUID) -> ReviewOrderInfo | None:
        order = PublicConsumerOrder.objects.filter(id=order_id).first()
        if order is None:
            return None
        item_ids = frozenset(
            PublicOrderItem.objects.filter(order_id=order.id).values_list(
                "menu_item_id", flat=True
            )
        )
        return ReviewOrderInfo(
            id=order.id,
            tenant_id=order.tenant_id,
            user_id=order.user_id,
            status=order.status,
            menu_item_ids=item_ids,
        )

    def existing_reviewed_item_ids(
        self, *, order_id: UUID, menu_item_ids: list[UUID]
    ) -> set[UUID]:
        return set(
            PublicItemReview.objects.filter(
                order_id=order_id,
                menu_item_id__in=menu_item_ids,
            ).values_list("menu_item_id", flat=True)
        )

    def create_reviews(
        self,
        *,
        tenant_id: UUID,
        order_id: UUID,
        user_id: UUID,
        entries: list[ValidatedReviewInput],
    ) -> list[ItemReviewDTO]:
        created = [
            PublicItemReview.objects.create(
                id=uuid.uuid4(),
                tenant_id=tenant_id,
                order_id=order_id,
                menu_item_id=e.menu_item_id,
                user_id=user_id,
                rating=e.rating,
                feedback_text=e.feedback_text,
            )
            for e in entries
        ]
        return [
            ItemReviewDTO(
                id=r.id,
                order_id=r.order_id,
                menu_item_id=r.menu_item_id,
                rating=r.rating,
                feedback_text=r.feedback_text,
                admin_reply=r.admin_reply,
                created_at=r.created_at,
            )
            for r in created
        ]
