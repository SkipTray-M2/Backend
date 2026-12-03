"""Use cases for Canteen Admin menu CRUD."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from application.common.uow import UnitOfWork
from application.ports import CanteenInventoryRepository, CanteenMenuRepository
from domain.canteens.menu_rules import validate_menu_item_data
from domain.common.exceptions import ForbiddenDomainException, NotFoundDomainException


def _verify_canteen_scope(*, actor, canteen_id: UUID) -> None:
    if getattr(actor, "canteen_id", None) is None or str(actor.canteen_id) != str(canteen_id):
        raise ForbiddenDomainException("You can only manage your assigned canteen.")


def list_canteen_menu_items(
    *,
    actor,
    canteen_id: UUID,
    menu_repo: CanteenMenuRepository,
) -> list[Any]:
    _verify_canteen_scope(actor=actor, canteen_id=canteen_id)
    return menu_repo.list_items(tenant_id=actor.tenant_id, canteen_id=canteen_id)


def upsert_menu_item(
    *,
    actor,
    canteen_id: UUID,
    payload: dict,
    menu_repo: CanteenMenuRepository,
    inventory_repo: CanteenInventoryRepository,
    uow: UnitOfWork,
    item_id: UUID | None = None,
) -> Any:
    _verify_canteen_scope(actor=actor, canteen_id=canteen_id)

    with uow:
        existing = None
        if item_id is not None:
            existing = menu_repo.get_item(
                item_id=item_id,
                tenant_id=actor.tenant_id,
                canteen_id=canteen_id,
            )
            if existing is None:
                raise NotFoundDomainException("Menu item not found.", code="MENU_ITEM_NOT_FOUND")

        merged = {
            "name": payload.get("name", existing.name if existing else ""),
            "price": payload.get("price", existing.price if existing else "0"),
            "veg_non_veg": payload.get("veg_non_veg", existing.veg_non_veg if existing else "VEG"),
            "category": payload.get("category", existing.category if existing else ""),
            "prep_time_minutes": payload.get(
                "prep_time_minutes", existing.prep_time_minutes if existing else 10
            ),
            "gst_rate_percent": payload.get(
                "gst_rate_percent", existing.gst_rate_percent if existing else "5.00"
            ),
            "hsn_code": payload.get("hsn_code", existing.hsn_code if existing else "996331"),
        }
        validated = validate_menu_item_data(**merged)

        inv_product_id = payload.get(
            "inv_product_id",
            existing.inv_product_id if existing else None,
        )
        is_sold_out = payload.get("is_sold_out", existing.is_sold_out if existing else False)
        if inv_product_id is not None:
            product = inventory_repo.get_product(
                product_id=inv_product_id,
                tenant_id=actor.tenant_id,
                canteen_id=canteen_id,
            )
            if product is None:
                raise NotFoundDomainException(
                    "Linked inventory product not found in this canteen.",
                    code="INV_PRODUCT_NOT_FOUND",
                )
            if product.current_stock == 0:
                is_sold_out = True

        data = {
            **validated,
            "description": payload.get("description", existing.description if existing else "") or "",
            "inv_product_id": inv_product_id,
            "is_sold_out": bool(is_sold_out),
            "is_active": bool(payload.get("is_active", existing.is_active if existing else True)),
        }
        if existing is None:
            return menu_repo.create_item(
                tenant_id=actor.tenant_id,
                canteen_id=canteen_id,
                data=data,
            )
        return menu_repo.update_item(existing, data)


def delete_menu_item(
    *,
    actor,
    canteen_id: UUID,
    item_id: UUID,
    menu_repo: CanteenMenuRepository,
    uow: UnitOfWork,
) -> None:
    _verify_canteen_scope(actor=actor, canteen_id=canteen_id)
    with uow:
        deleted = menu_repo.delete_item(
            item_id=item_id,
            tenant_id=actor.tenant_id,
            canteen_id=canteen_id,
        )
        if deleted == 0:
            raise NotFoundDomainException("Menu item not found.", code="MENU_ITEM_NOT_FOUND")
