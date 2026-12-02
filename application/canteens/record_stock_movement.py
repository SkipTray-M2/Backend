"""Use cases for concurrency-safe inventory products and immutable stock ledger."""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID
import uuid

from domain.canteens.inventory_rules import compute_next_stock
from domain.common.exceptions import (
    ForbiddenDomainException,
    NotFoundDomainException,
    ValidationDomainException,
)
from infrastructure.persistence.models import (
    PublicInvProduct,
    PublicInvTransaction,
    PublicMenuItem,
)
from infrastructure.persistence.uow import DjangoUnitOfWork


def _verify_canteen_scope(*, actor, canteen_id: UUID) -> None:
    if getattr(actor, "canteen_id", None) is None or str(actor.canteen_id) != str(canteen_id):
        raise ForbiddenDomainException("You can only manage your assigned canteen.")


def list_inventory_products(*, actor, canteen_id: UUID) -> list[PublicInvProduct]:
    _verify_canteen_scope(actor=actor, canteen_id=canteen_id)
    return list(
        PublicInvProduct.objects.filter(
            tenant_id=actor.tenant_id,
            canteen_id=canteen_id,
        ).order_by("name")
    )


def create_inventory_product(
    *,
    actor,
    canteen_id: UUID,
    name: str,
    unit: str = "pcs",
    current_stock: Decimal = Decimal("0.00"),
    reorder_level: Decimal = Decimal("0.00"),
) -> PublicInvProduct:
    _verify_canteen_scope(actor=actor, canteen_id=canteen_id)
    cleaned_name = (name or "").strip()
    if not cleaned_name or len(cleaned_name) > 120:
        raise ValidationDomainException("Product name must be 1 to 120 characters.", code="INVALID_PRODUCT_NAME")
    if Decimal(str(current_stock)) < Decimal("0.00"):
        raise ValidationDomainException("Initial stock cannot be negative.", code="NEGATIVE_STOCK_NOT_ALLOWED")

    with DjangoUnitOfWork():
        return PublicInvProduct.objects.create(
            id=uuid.uuid4(),
            tenant_id=actor.tenant_id,
            canteen_id=canteen_id,
            name=cleaned_name,
            unit=(unit or "pcs").strip()[:32] or "pcs",
            current_stock=Decimal(str(current_stock)).quantize(Decimal("0.01")),
            reorder_level=Decimal(str(reorder_level)).quantize(Decimal("0.01")),
        )


def list_inventory_ledger(
    *,
    actor,
    canteen_id: UUID,
    product_id: UUID | None = None,
) -> list[PublicInvTransaction]:
    _verify_canteen_scope(actor=actor, canteen_id=canteen_id)
    qs = PublicInvTransaction.objects.filter(
        tenant_id=actor.tenant_id,
        canteen_id=canteen_id,
    )
    if product_id is not None:
        qs = qs.filter(product_id=product_id)
    return list(qs.order_by("-created_at"))


def record_stock_movement(
    *,
    actor,
    canteen_id: UUID,
    product_id: UUID,
    movement_type: str,
    quantity_delta: Decimal | str | int | float,
    reason: str = "",
) -> dict:
    """Lock inv_products row, validate non-negative stock, log ledger, and sync menu_items.is_sold_out."""
    _verify_canteen_scope(actor=actor, canteen_id=canteen_id)

    with DjangoUnitOfWork():
        product = (
            PublicInvProduct.objects.select_for_update()
            .filter(
                id=product_id,
                tenant_id=actor.tenant_id,
                canteen_id=canteen_id,
            )
            .first()
        )
        if product is None:
            raise NotFoundDomainException("Inventory product not found.", code="INV_PRODUCT_NOT_FOUND")

        signed_delta, new_stock, is_sold_out = compute_next_stock(
            current_stock=product.current_stock,
            movement_type=movement_type,
            quantity_delta=quantity_delta,
        )

        product.current_stock = new_stock
        product.save(update_fields=["current_stock", "updated_at"])

        tx = PublicInvTransaction.objects.create(
            id=uuid.uuid4(),
            tenant_id=actor.tenant_id,
            canteen_id=canteen_id,
            product_id=product.id,
            actor_id=actor.id,
            movement_type=movement_type.strip().upper(),
            quantity_delta=signed_delta,
            resulting_stock=new_stock,
            reason=(reason or "").strip()[:255],
        )

        synced_count = PublicMenuItem.objects.filter(
            tenant_id=actor.tenant_id,
            canteen_id=canteen_id,
            inv_product_id=product.id,
        ).update(is_sold_out=is_sold_out)

    return {
        "transaction_id": tx.id,
        "product_id": product.id,
        "movement_type": tx.movement_type,
        "quantity_delta": tx.quantity_delta,
        "current_stock": product.current_stock,
        "is_sold_out_synced": is_sold_out,
        "synced_menu_items_count": synced_count,
    }
