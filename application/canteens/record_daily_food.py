"""Use case for daily fresh-food closeout upsert (inv_daily_food)."""

from __future__ import annotations

from datetime import date
from typing import Any
from uuid import UUID

from application.common.uow import UnitOfWork
from application.ports import CanteenInventoryRepository, CanteenMenuRepository
from domain.canteens.inventory_rules import validate_daily_food_quantities
from domain.common.exceptions import ForbiddenDomainException, NotFoundDomainException


def record_daily_food(
    *,
    actor,
    canteen_id: UUID,
    item_id: UUID,
    record_date: date,
    prepared_qty: int,
    leftover_qty: int,
    menu_repo: CanteenMenuRepository,
    inventory_repo: CanteenInventoryRepository,
    uow: UnitOfWork,
    notes: str = "",
) -> Any:
    if getattr(actor, "canteen_id", None) is None or str(actor.canteen_id) != str(canteen_id):
        raise ForbiddenDomainException("You can only manage your assigned canteen.")

    prep, left = validate_daily_food_quantities(
        prepared_qty=prepared_qty,
        leftover_qty=leftover_qty,
    )

    with uow:
        if not menu_repo.item_exists(
            item_id=item_id,
            tenant_id=actor.tenant_id,
            canteen_id=canteen_id,
        ):
            raise NotFoundDomainException("Menu item not found in this canteen.", code="MENU_ITEM_NOT_FOUND")

        return inventory_repo.upsert_daily_food(
            tenant_id=actor.tenant_id,
            canteen_id=canteen_id,
            item_id=item_id,
            record_date=record_date,
            prepared_qty=prep,
            leftover_qty=left,
            notes=(notes or "").strip()[:255],
            updated_by=actor.id,
        )
