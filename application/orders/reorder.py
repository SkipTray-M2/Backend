"""One-Tap Reorder Preview and Execution use cases (PRD 1B — Dev 2)."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from application.orders.consumer_use_cases import (
    OneTapReorderPreviewUseCase as _SharedOneTapReorderPreviewUseCase,
    OneTapReorderUseCase as _SharedOneTapReorderUseCase,
    PlaceOrderUseCase,
)
from application.ports import CanteenRepository, FavoriteRepository, MenuRepository, OrderRepository
from domain.common.exceptions import ValidationDomainException

__all__ = [
    "OneTapReorderPreviewUseCase",
    "OneTapReorderUseCase",
]


class OneTapReorderPreviewUseCase:
    """Preview a reorder from a prior COLLECTED order or PRESET favorite."""

    def __init__(
        self,
        order_repo: OrderRepository,
        favorite_repo: FavoriteRepository,
        menu_repo: MenuRepository,
        canteen_repo: CanteenRepository,
    ) -> None:
        self._canteen_repo = canteen_repo
        self._delegate = _SharedOneTapReorderPreviewUseCase(
            order_repo=order_repo,
            favorite_repo=favorite_repo,
            menu_repo=menu_repo,
            canteen_repo=canteen_repo,
        )

    def execute(
        self,
        *,
        tenant_id: UUID,
        user_id: UUID,
        source_type: str,
        source_id: UUID,
        now_ist: datetime | None = None,
    ) -> dict[str, Any]:
        preview = self._delegate.execute(
            tenant_id=tenant_id,
            user_id=user_id,
            source_type=source_type,
            source_id=source_id,
            now_ist=now_ist,
        )
        canteen = self._canteen_repo.get_canteen(preview["canteen_id"], tenant_id=tenant_id)
        if canteen is None or not canteen.get("is_active", False):
            preview["next_feasible_slot"] = None
            preview["can_reorder"] = False
        return preview


class OneTapReorderUseCase:
    """Execute a reorder from ORDER or PRESET by delegating atomically to PlaceOrderUseCase."""

    def __init__(
        self,
        order_repo: OrderRepository,
        favorite_repo: FavoriteRepository,
        menu_repo: MenuRepository,
        canteen_repo: CanteenRepository,
        place_order_uc: PlaceOrderUseCase,
    ) -> None:
        self._delegate = _SharedOneTapReorderUseCase(
            order_repo=order_repo,
            favorite_repo=favorite_repo,
            menu_repo=menu_repo,
            canteen_repo=canteen_repo,
            place_order_uc=place_order_uc,
        )

    def execute(
        self,
        *,
        tenant_id: UUID,
        user_id: UUID,
        source_type: str,
        source_id: UUID,
        pickup_time: str | None,
        is_takeaway: bool,
        exclude_item_ids: list[UUID] | None,
        idempotency_key: str,
        now_ist: datetime | None = None,
    ) -> dict[str, Any]:
        if not idempotency_key or not idempotency_key.strip():
            raise ValidationDomainException(
                "idempotency_key is required.",
                code="MISSING_IDEMPOTENCY_KEY",
            )
        normalized_slot = pickup_time.strip() if isinstance(pickup_time, str) else pickup_time
        return self._delegate.execute(
            tenant_id=tenant_id,
            user_id=user_id,
            source_type=source_type,
            source_id=source_id,
            pickup_time=normalized_slot or None,
            is_takeaway=is_takeaway,
            exclude_item_ids=exclude_item_ids,
            idempotency_key=idempotency_key.strip(),
            now_ist=now_ist,
        )
