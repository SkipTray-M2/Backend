"""Canteen Admin inventory and daily food tracking use cases (PRD 3B)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any, Callable
from uuid import UUID

from application.common.uow import UnitOfWork
from application.ports import InventoryRepository, MenuRepository
from domain.canteens.entities import (
    InventoryProductEntity,
    apply_stock_movement,
    normalize_transaction_type,
)
from domain.common.exceptions import NotFoundDomainException, ValidationDomainException


class ListInventoryProductsUseCase:
    def __init__(self, inventory_repo: InventoryRepository) -> None:
        self._inventory_repo = inventory_repo

    def execute(self, *, canteen_id: UUID) -> list[dict[str, Any]]:
        return self._inventory_repo.list_products(canteen_id)


class CreateInventoryProductUseCase:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        inventory_repo: InventoryRepository,
    ) -> None:
        self._uow_factory = uow_factory
        self._inventory_repo = inventory_repo

    def execute(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        product_name: str,
        product_type: str = "PREPARED",
        selling_price: Decimal | str | int | float = "0.00",
        current_stock: int = 0,
        min_stock: int = 0,
        category: str | None = None,
        sku: str | None = None,
        purchase_price: Decimal | str | int | float | None = None,
    ) -> dict[str, Any]:
        entity = InventoryProductEntity(
            product_name=product_name,
            product_type=product_type,
            selling_price=Decimal(str(selling_price)),
            current_stock=current_stock,
            min_stock=min_stock,
            category=category,
            sku=sku,
            purchase_price=Decimal(str(purchase_price)) if purchase_price is not None else None,
        )
        with self._uow_factory():
            return self._inventory_repo.create_product(
                tenant_id=tenant_id,
                canteen_id=canteen_id,
                entity=entity,
            )


class ListInventoryLedgerUseCase:
    def __init__(self, inventory_repo: InventoryRepository) -> None:
        self._inventory_repo = inventory_repo

    def execute(
        self,
        *,
        canteen_id: UUID,
        product_id: UUID | None = None,
        page: int = 1,
        page_size: int = 25,
    ) -> dict[str, Any]:
        return self._inventory_repo.list_ledger(
            canteen_id=canteen_id,
            product_id=product_id,
            page=max(1, page),
            page_size=max(1, min(page_size, 100)),
        )


class RecordStockMovementUseCase:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        inventory_repo: InventoryRepository,
        menu_repo: MenuRepository,
    ) -> None:
        self._uow_factory = uow_factory
        self._inventory_repo = inventory_repo
        self._menu_repo = menu_repo

    def execute(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        actor_id: UUID,
        product_id: UUID,
        transaction_type: str,
        quantity: int,
        notes: str = "",
    ) -> dict[str, Any]:
        with self._uow_factory():
            products = self._inventory_repo.get_products_by_ids([product_id], for_update=True)
            if not products or products[0]["canteen_id"] != canteen_id:
                raise NotFoundDomainException("Inventory product not found.", code="PRODUCT_NOT_FOUND")
            product = products[0]

            delta, new_stock = apply_stock_movement(
                current_stock=int(product["current_stock"]),
                transaction_type=transaction_type,
                quantity=quantity,
            )
            updated_product = self._inventory_repo.update_product_stock(
                product_id=product_id,
                new_stock=new_stock,
            )
            tx = self._inventory_repo.append_transaction(
                tenant_id=tenant_id,
                canteen_id=canteen_id,
                product_id=product_id,
                transaction_type=normalize_transaction_type(transaction_type),
                quantity=delta,
                notes=(notes or "").strip(),
                created_by=actor_id,
            )
            self._menu_repo.sync_sold_out_for_product(
                product_id=product_id,
                is_sold_out=(new_stock == 0),
            )
            return {"product": updated_product, "transaction": tx}


class RecordDailyFoodUseCase:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        inventory_repo: InventoryRepository,
    ) -> None:
        self._uow_factory = uow_factory
        self._inventory_repo = inventory_repo

    def execute(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        product_id: UUID,
        record_date: date,
        opening_quantity: int,
        wasted_quantity: int,
        sold_quantity: int = 0,
    ) -> dict[str, Any]:
        if opening_quantity < 0 or wasted_quantity < 0 or sold_quantity < 0:
            raise ValidationDomainException(
                "Daily food quantities must be non-negative.",
                code="INVALID_QUANTITY",
            )
        with self._uow_factory():
            products = self._inventory_repo.get_products_by_ids([product_id])
            if not products or products[0]["canteen_id"] != canteen_id:
                raise NotFoundDomainException("Inventory product not found.", code="PRODUCT_NOT_FOUND")
            return self._inventory_repo.upsert_daily_food(
                tenant_id=tenant_id,
                canteen_id=canteen_id,
                product_id=product_id,
                record_date=record_date,
                opening_quantity=opening_quantity,
                sold_quantity=sold_quantity,
                wasted_quantity=wasted_quantity,
            )
