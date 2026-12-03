"""Use cases for canteen_tax_configs."""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from uuid import UUID

from application.common.uow import UnitOfWork
from application.ports import CanteenConfigRepository
from domain.canteens.tax_rules import validate_tax_config
from domain.common.exceptions import ForbiddenDomainException


def _verify_canteen_scope(*, actor, canteen_id: UUID) -> None:
    if getattr(actor, "canteen_id", None) is None or str(actor.canteen_id) != str(canteen_id):
        raise ForbiddenDomainException("You can only manage your assigned canteen.")


def get_canteen_tax_config(
    *,
    actor,
    canteen_id: UUID,
    config_repo: CanteenConfigRepository,
) -> dict[str, Any]:
    _verify_canteen_scope(actor=actor, canteen_id=canteen_id)
    config = config_repo.get_tax_config(tenant_id=actor.tenant_id, canteen_id=canteen_id)
    if config is None:
        return {
            "canteen_id": canteen_id,
            "gst_rate_percent": Decimal("5.00"),
            "gstin": "",
            "is_tax_inclusive": True,
        }
    return {
        "canteen_id": config.canteen_id,
        "gst_rate_percent": config.gst_rate_percent,
        "gstin": config.gstin,
        "is_tax_inclusive": config.is_tax_inclusive,
    }


def update_canteen_tax_config(
    *,
    actor,
    canteen_id: UUID,
    gst_rate_percent,
    config_repo: CanteenConfigRepository,
    uow: UnitOfWork,
    gstin: str = "",
    is_tax_inclusive: bool = True,
) -> Any:
    _verify_canteen_scope(actor=actor, canteen_id=canteen_id)
    validated = validate_tax_config(
        gst_rate_percent=gst_rate_percent,
        gstin=gstin,
        is_tax_inclusive=is_tax_inclusive,
    )

    with uow:
        return config_repo.upsert_tax_config(
            tenant_id=actor.tenant_id,
            canteen_id=canteen_id,
            gst_rate_percent=validated["gst_rate_percent"],
            gstin=validated["gstin"],
            is_tax_inclusive=validated["is_tax_inclusive"],
        )
