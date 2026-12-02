"""Use cases for Canteen Admin menu CRUD."""

from __future__ import annotations

from uuid import UUID
import uuid

from domain.canteens.menu_rules import validate_menu_item_data
from domain.common.exceptions import ForbiddenDomainException, NotFoundDomainException
from infrastructure.persistence.models import PublicInvProduct, PublicMenuItem
from infrastructure.persistence.uow import DjangoUnitOfWork


def _verify_canteen_scope(*, actor, canteen_id: UUID) -> None:
    if getattr(actor, "canteen_id", None) is None or str(actor.canteen_id) != str(canteen_id):
        raise ForbiddenDomainException("You can only manage your assigned canteen.")


def list_canteen_menu_items(*, actor, canteen_id: UUID) -> list[PublicMenuItem]:
    _verify_canteen_scope(actor=actor, canteen_id=canteen_id)
    return list(
        PublicMenuItem.objects.filter(
            tenant_id=actor.tenant_id,
            canteen_id=canteen_id,
        ).order_by("category", "name")
    )


def upsert_menu_item(
    *,
    actor,
    canteen_id: UUID,
    item_id: UUID | None = None,
    payload: dict,
) -> PublicMenuItem:
    _verify_canteen_scope(actor=actor, canteen_id=canteen_id)

    with DjangoUnitOfWork():
        existing = None
        if item_id is not None:
            existing = PublicMenuItem.objects.filter(
                id=item_id,
                tenant_id=actor.tenant_id,
                canteen_id=canteen_id,
            ).first()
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
            product = PublicInvProduct.objects.filter(
                id=inv_product_id,
                tenant_id=actor.tenant_id,
                canteen_id=canteen_id,
            ).first()
            if product is None:
                raise NotFoundDomainException(
                    "Linked inventory product not found in this canteen.",
                    code="INV_PRODUCT_NOT_FOUND",
                )
            if product.current_stock == 0:
                is_sold_out = True

        description = payload.get("description", existing.description if existing else "")
        is_active = payload.get("is_active", existing.is_active if existing else True)

        if existing is None:
            return PublicMenuItem.objects.create(
                id=uuid.uuid4(),
                tenant_id=actor.tenant_id,
                canteen_id=canteen_id,
                description=description or "",
                inv_product_id=inv_product_id,
                is_sold_out=bool(is_sold_out),
                is_active=bool(is_active),
                **validated,
            )

        for field, value in validated.items():
            setattr(existing, field, value)
        existing.description = description or ""
        existing.inv_product_id = inv_product_id
        existing.is_sold_out = bool(is_sold_out)
        existing.is_active = bool(is_active)
        existing.save()
        return existing


def delete_menu_item(*, actor, canteen_id: UUID, item_id: UUID) -> None:
    _verify_canteen_scope(actor=actor, canteen_id=canteen_id)
    with DjangoUnitOfWork():
        deleted, _ = PublicMenuItem.objects.filter(
            id=item_id,
            tenant_id=actor.tenant_id,
            canteen_id=canteen_id,
        ).delete()
        if deleted == 0:
            raise NotFoundDomainException("Menu item not found.", code="MENU_ITEM_NOT_FOUND")
