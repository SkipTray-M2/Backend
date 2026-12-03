"""Application use cases for PRD 3B Canteen Inventory & Daily Food Tracking."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Protocol
from uuid import UUID

from application.canteens.admin_menu import AdminActor, assert_canteen_admin_scope
from application.common.uow import UnitOfWork
from domain.canteens.inventory_rules import (
    compute_stock_movement,
    validate_daily_food_quantities,
    validate_product_type,
)
from domain.common.exceptions import NotFoundDomainException, ValidationDomainException


@dataclass(frozen=True)
class InvProductRecord:
    id: UUID
    tenant_id: UUID
    canteen_id: UUID
    product_name: str
    category: str | None
    product_type: str
    sku: str | None
    purchase_price: Decimal | None
    selling_price: Decimal
    current_stock: Decimal
    min_stock: Decimal
    expiry_date: date | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class InvTransactionRecord:
    id: UUID
    product_id: UUID
    transaction_type: str
    quantity: Decimal
    notes: str | None
    created_by: UUID | None
    created_at: datetime


@dataclass(frozen=True)
class InvDailyFoodRecord:
    id: UUID
    product_id: UUID
    record_date: date
    opening_quantity: Decimal
    sold_quantity: Decimal
    wasted_quantity: Decimal
    updated_at: datetime


class CanteenInventoryRepository(Protocol):
    def list_products(
        self, *, tenant_id: UUID, canteen_id: UUID
    ) -> list[InvProductRecord]: ...

    def create_product(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        product_name: str,
        category: str | None,
        product_type: str,
        sku: str | None,
        purchase_price: Decimal | None,
        selling_price: Decimal,
        current_stock: Decimal,
        min_stock: Decimal,
        expiry_date: date | None,
    ) -> InvProductRecord: ...

    def list_ledger(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        product_id: UUID | None,
        page: int,
        limit: int,
    ) -> dict[str, Any]: ...

    def get_product_for_update(
        self, *, product_id: UUID, tenant_id: UUID, canteen_id: UUID
    ) -> InvProductRecord | None: ...

    def update_product_stock_and_sync_menu(
        self,
        *,
        product_id: UUID,
        canteen_id: UUID,
        new_stock: Decimal,
        is_sold_out: bool,
        now_utc: datetime,
    ) -> InvProductRecord: ...

    def append_transaction(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        product_id: UUID,
        transaction_type: str,
        quantity: Decimal,
        notes: str | None,
        created_by: UUID,
    ) -> InvTransactionRecord: ...

    def product_exists_in_canteen(
        self, *, product_id: UUID, tenant_id: UUID, canteen_id: UUID
    ) -> bool: ...

    def upsert_daily_food(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        product_id: UUID,
        record_date: date,
        opening_quantity: Decimal,
        sold_quantity: Decimal,
        wasted_quantity: Decimal,
        created_by: UUID,
        now_utc: datetime,
    ) -> InvDailyFoodRecord: ...


class ListInventoryProducts:
    def __init__(self, repo: CanteenInventoryRepository) -> None:
        self._repo = repo

    def execute(self, *, actor: AdminActor, canteen_id: UUID) -> list[InvProductRecord]:
        assert_canteen_admin_scope(actor, canteen_id)
        return self._repo.list_products(
            tenant_id=actor.tenant_id, canteen_id=canteen_id
        )


@dataclass(frozen=True)
class CreateInventoryProductCommand:
    actor: AdminActor
    canteen_id: UUID
    product_name: str
    product_type: str
    selling_price: Decimal | str | int | float
    category: str | None = None
    sku: str | None = None
    purchase_price: Decimal | str | int | float | None = None
    current_stock: Decimal | str | int | float = 0
    min_stock: Decimal | str | int | float = 0
    expiry_date: date | None = None


class CreateInventoryProduct:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        repo: CanteenInventoryRepository,
    ) -> None:
        self._uow_factory = uow_factory
        self._repo = repo

    def execute(self, cmd: CreateInventoryProductCommand) -> InvProductRecord:
        assert_canteen_admin_scope(cmd.actor, cmd.canteen_id)
        name = (cmd.product_name or "").strip()
        if not name or len(name) > 120:
            raise ValidationDomainException(
                "product_name must be 1 to 120 characters.",
                code="INVALID_PRODUCT_NAME",
            )
        ptype = validate_product_type(cmd.product_type)
        selling = Decimal(str(cmd.selling_price))
        if selling < Decimal(0):
            raise ValidationDomainException(
                "selling_price must be >= 0.", code="INVALID_PRICE"
            )
        stock = Decimal(str(cmd.current_stock))
        min_stock = Decimal(str(cmd.min_stock))
        if stock < Decimal(0) or min_stock < Decimal(0):
            raise ValidationDomainException(
                "Stock quantities must be >= 0.", code="INVALID_STOCK"
            )
        purchase = (
            Decimal(str(cmd.purchase_price)) if cmd.purchase_price is not None else None
        )

        with self._uow_factory():
            return self._repo.create_product(
                tenant_id=cmd.actor.tenant_id,
                canteen_id=cmd.canteen_id,
                product_name=name,
                category=(cmd.category or "").strip() or None,
                product_type=ptype,
                sku=(cmd.sku or "").strip() or None,
                purchase_price=purchase,
                selling_price=selling,
                current_stock=stock,
                min_stock=min_stock,
                expiry_date=cmd.expiry_date,
            )


class ListInventoryLedger:
    def __init__(self, repo: CanteenInventoryRepository) -> None:
        self._repo = repo

    def execute(
        self,
        *,
        actor: AdminActor,
        canteen_id: UUID,
        product_id: UUID | None = None,
        page: int = 1,
        limit: int = 25,
    ) -> dict[str, Any]:
        assert_canteen_admin_scope(actor, canteen_id)
        return self._repo.list_ledger(
            tenant_id=actor.tenant_id,
            canteen_id=canteen_id,
            product_id=product_id,
            page=max(1, page),
            limit=max(1, min(limit, 100)),
        )


@dataclass(frozen=True)
class RecordStockMovementCommand:
    actor: AdminActor
    canteen_id: UUID
    product_id: UUID
    transaction_type: str
    quantity: Decimal | str | int | float
    notes: str | None = None


class RecordStockMovement:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        repo: CanteenInventoryRepository,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._repo = repo
        self._clock = clock or (lambda: datetime.now(UTC))

    def execute(self, cmd: RecordStockMovementCommand) -> dict[str, Any]:
        assert_canteen_admin_scope(cmd.actor, cmd.canteen_id)
        now_utc = self._clock()
        if now_utc.tzinfo is None:
            now_utc = now_utc.replace(tzinfo=UTC)

        with self._uow_factory():
            product = self._repo.get_product_for_update(
                product_id=cmd.product_id,
                tenant_id=cmd.actor.tenant_id,
                canteen_id=cmd.canteen_id,
            )
            if product is None:
                raise NotFoundDomainException(
                    "Inventory product not found.", code="INV_PRODUCT_NOT_FOUND"
                )

            db_type, signed_delta, new_stock, is_sold_out = compute_stock_movement(
                current_stock=product.current_stock,
                transaction_type=cmd.transaction_type,
                quantity=cmd.quantity,
                product_name=product.product_name,
            )

            updated_prod = self._repo.update_product_stock_and_sync_menu(
                product_id=product.id,
                canteen_id=cmd.canteen_id,
                new_stock=new_stock,
                is_sold_out=is_sold_out,
                now_utc=now_utc,
            )
            cleaned_notes = (cmd.notes or "").strip()[:500] or None
            tx = self._repo.append_transaction(
                tenant_id=cmd.actor.tenant_id,
                canteen_id=cmd.canteen_id,
                product_id=product.id,
                transaction_type=db_type,
                quantity=signed_delta,
                notes=cleaned_notes,
                created_by=cmd.actor.user_id,
            )

        return {
            "transaction_id": str(tx.id),
            "product_id": str(updated_prod.id),
            "transaction_type": tx.transaction_type,
            "quantity": f"{tx.quantity:.2f}",
            "current_stock": f"{updated_prod.current_stock:.2f}",
            "is_sold_out_synced": is_sold_out,
        }


@dataclass(frozen=True)
class RecordDailyFoodCommand:
    actor: AdminActor
    canteen_id: UUID
    product_id: UUID
    record_date: date
    opening_quantity: Decimal | str | int | float
    sold_quantity: Decimal | str | int | float = 0
    wasted_quantity: Decimal | str | int | float = 0


class RecordDailyFood:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        repo: CanteenInventoryRepository,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._repo = repo
        self._clock = clock or (lambda: datetime.now(UTC))

    def execute(self, cmd: RecordDailyFoodCommand) -> InvDailyFoodRecord:
        assert_canteen_admin_scope(cmd.actor, cmd.canteen_id)
        opening, sold, wasted = validate_daily_food_quantities(
            opening_quantity=cmd.opening_quantity,
            sold_quantity=cmd.sold_quantity,
            wasted_quantity=cmd.wasted_quantity,
        )
        now_utc = self._clock()
        if now_utc.tzinfo is None:
            now_utc = now_utc.replace(tzinfo=UTC)

        with self._uow_factory():
            if not self._repo.product_exists_in_canteen(
                product_id=cmd.product_id,
                tenant_id=cmd.actor.tenant_id,
                canteen_id=cmd.canteen_id,
            ):
                raise NotFoundDomainException(
                    "Inventory product not found.", code="INV_PRODUCT_NOT_FOUND"
                )
            return self._repo.upsert_daily_food(
                tenant_id=cmd.actor.tenant_id,
                canteen_id=cmd.canteen_id,
                product_id=cmd.product_id,
                record_date=cmd.record_date,
                opening_quantity=opening,
                sold_quantity=sold,
                wasted_quantity=wasted,
                created_by=cmd.actor.user_id,
                now_utc=now_utc,
            )
