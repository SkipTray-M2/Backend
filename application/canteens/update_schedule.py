"""Use cases for canteen lunch_slot_configs."""

from __future__ import annotations

from uuid import UUID
import uuid

from domain.canteens.tax_rules import validate_lunch_schedule
from domain.common.exceptions import ForbiddenDomainException
from infrastructure.persistence.models import PublicLunchSlotConfig
from infrastructure.persistence.uow import DjangoUnitOfWork


def _verify_canteen_scope(*, actor, canteen_id: UUID) -> None:
    if getattr(actor, "canteen_id", None) is None or str(actor.canteen_id) != str(canteen_id):
        raise ForbiddenDomainException("You can only manage your assigned canteen.")


def get_canteen_schedule(*, actor, canteen_id: UUID) -> dict:
    _verify_canteen_scope(actor=actor, canteen_id=canteen_id)
    config = PublicLunchSlotConfig.objects.filter(
        tenant_id=actor.tenant_id,
        canteen_id=canteen_id,
    ).first()
    if config is None:
        return {
            "canteen_id": canteen_id,
            "slot_mode": "FIXED",
            "timezone": "Asia/Kolkata",
            "slots": [],
        }
    return {
        "canteen_id": config.canteen_id,
        "slot_mode": config.slot_mode,
        "timezone": config.timezone,
        "slots": config.slots,
    }


def update_canteen_schedule(
    *,
    actor,
    canteen_id: UUID,
    slot_mode: str,
    slots: list[dict],
) -> PublicLunchSlotConfig:
    _verify_canteen_scope(actor=actor, canteen_id=canteen_id)
    validated = validate_lunch_schedule(slot_mode=slot_mode, slots=slots)

    with DjangoUnitOfWork():
        existing = (
            PublicLunchSlotConfig.objects.select_for_update()
            .filter(tenant_id=actor.tenant_id, canteen_id=canteen_id)
            .first()
        )
        if existing is None:
            return PublicLunchSlotConfig.objects.create(
                id=uuid.uuid4(),
                tenant_id=actor.tenant_id,
                canteen_id=canteen_id,
                **validated,
            )
        existing.slot_mode = validated["slot_mode"]
        existing.timezone = validated["timezone"]
        existing.slots = validated["slots"]
        existing.save()
        return existing
