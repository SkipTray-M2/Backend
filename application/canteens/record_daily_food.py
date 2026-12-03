"""Use case for daily fresh-food closeout upsert (inv_daily_food)."""

from __future__ import annotations

from datetime import date
from uuid import UUID
import uuid

from domain.canteens.inventory_rules import validate_daily_food_quantities
from domain.common.exceptions import ForbiddenDomainException, NotFoundDomainException
from infrastructure.persistence.models import PublicInvDailyFood, PublicMenuItem
from infrastructure.persistence.uow import DjangoUnitOfWork


def record_daily_food(
    *,
    actor,
    canteen_id: UUID,
    item_id: UUID,
    record_date: date,
    prepared_qty: int,
    leftover_qty: int,
    notes: str = "",
) -> PublicInvDailyFood:
    if getattr(actor, "canteen_id", None) is None or str(actor.canteen_id) != str(canteen_id):
        raise ForbiddenDomainException("You can only manage your assigned canteen.")

    prep, left = validate_daily_food_quantities(
        prepared_qty=prepared_qty,
        leftover_qty=leftover_qty,
    )

    with DjangoUnitOfWork():
        item_exists = PublicMenuItem.objects.filter(
            id=item_id,
            tenant_id=actor.tenant_id,
            canteen_id=canteen_id,
        ).exists()
        if not item_exists:
            raise NotFoundDomainException("Menu item not found in this canteen.", code="MENU_ITEM_NOT_FOUND")

        existing = (
            PublicInvDailyFood.objects.select_for_update()
            .filter(
                tenant_id=actor.tenant_id,
                canteen_id=canteen_id,
                item_id=item_id,
                record_date=record_date,
            )
            .first()
        )
        if existing is None:
            return PublicInvDailyFood.objects.create(
                id=uuid.uuid4(),
                tenant_id=actor.tenant_id,
                canteen_id=canteen_id,
                item_id=item_id,
                record_date=record_date,
                prepared_qty=prep,
                leftover_qty=left,
                notes=(notes or "").strip()[:255],
                updated_by=actor.id,
            )

        existing.prepared_qty = prep
        existing.leftover_qty = left
        existing.notes = (notes or "").strip()[:255]
        existing.updated_by = actor.id
        existing.save()
        return existing
