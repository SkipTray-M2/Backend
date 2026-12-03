"""Use cases for canteen lunch_slot_configs."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from application.common.uow import UnitOfWork
from application.ports import CanteenConfigRepository
from domain.canteens.tax_rules import validate_lunch_schedule
from domain.common.exceptions import ForbiddenDomainException


def _verify_canteen_scope(*, actor, canteen_id: UUID) -> None:
    if getattr(actor, "canteen_id", None) is None or str(actor.canteen_id) != str(canteen_id):
        raise ForbiddenDomainException("You can only manage your assigned canteen.")


def get_canteen_schedule(
    *,
    actor,
    canteen_id: UUID,
    config_repo: CanteenConfigRepository,
) -> dict[str, Any]:
    _verify_canteen_scope(actor=actor, canteen_id=canteen_id)
    config = config_repo.get_schedule(tenant_id=actor.tenant_id, canteen_id=canteen_id)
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
    config_repo: CanteenConfigRepository,
    uow: UnitOfWork,
) -> Any:
    _verify_canteen_scope(actor=actor, canteen_id=canteen_id)
    validated = validate_lunch_schedule(slot_mode=slot_mode, slots=slots)

    with uow:
        return config_repo.upsert_schedule(
            tenant_id=actor.tenant_id,
            canteen_id=canteen_id,
            slot_mode=validated["slot_mode"],
            timezone=validated["timezone"],
            slots=validated["slots"],
        )
