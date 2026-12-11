"""Canteen Admin use cases: menu items, schedule config, and tax config (PRD 3B)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Callable
from uuid import UUID

from application.canteens.consumer_use_cases import (
    config_entity_from_row,
    verify_canteen_in_tenant,
)
from application.common.uow import UnitOfWork
from application.ports import CanteenRepository, InventoryRepository, MenuRepository
from domain.canteens.entities import CanteenTaxConfigEntity, MenuItemEntity
from domain.canteens.scheduling import LunchSlotConfigEntity
from domain.common.exceptions import NotFoundDomainException, ValidationDomainException
from domain.orders.policies import resolve_max_items_per_order


class ListMenuItemsUseCase:
    def __init__(
        self,
        menu_repo: MenuRepository,
        canteen_repo: CanteenRepository | None = None,
    ) -> None:
        self._menu_repo = menu_repo
        self._canteen_repo = canteen_repo

    def execute(
        self,
        *,
        canteen_id: UUID,
        tenant_id: UUID | None = None,
        available_only: bool = False,
    ) -> list[dict[str, Any]]:
        if tenant_id is not None and self._canteen_repo is not None:
            canteen = verify_canteen_in_tenant(
                self._canteen_repo,
                canteen_id=canteen_id,
                tenant_id=tenant_id,
            )
            if available_only and not canteen.get("is_active", True):
                raise NotFoundDomainException("Canteen is not active.", code="CANTEEN_INACTIVE")
        items = self._menu_repo.list_menu_items(canteen_id)
        if available_only:
            return [item for item in items if not item.get("is_sold_out", False)]
        return items


class UpsertMenuItemUseCase:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        menu_repo: MenuRepository,
        inventory_repo: InventoryRepository,
    ) -> None:
        self._uow_factory = uow_factory
        self._menu_repo = menu_repo
        self._inventory_repo = inventory_repo

    def execute(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        item_id: UUID | None,
        payload: dict[str, Any],
        partial: bool = False,
    ) -> dict[str, Any]:
        with self._uow_factory():
            existing: dict[str, Any] | None = None
            if item_id is not None:
                found = self._menu_repo.get_menu_items_by_ids([item_id])
                if not found or found[0]["canteen_id"] != canteen_id or found[0]["tenant_id"] != tenant_id:
                    raise NotFoundDomainException("Menu item not found.", code="MENU_ITEM_NOT_FOUND")
                existing = found[0]

            merged = {**(existing or {}), **payload} if partial and existing else payload
            inv_pid = merged.get("inv_product_id")
            if inv_pid is not None:
                prods = self._inventory_repo.get_products_by_ids([inv_pid])
                if not prods or prods[0]["canteen_id"] != canteen_id:
                    raise ValidationDomainException(
                        "Linked inventory product does not belong to this canteen.",
                        code="INVALID_INV_PRODUCT",
                    )

            raw_short_desc = merged.get("short_description")
            if raw_short_desc is not None and not isinstance(raw_short_desc, str):
                raise ValidationDomainException(
                    "short_description must be a string.",
                    code="INVALID_SHORT_DESCRIPTION",
                )

            entity = MenuItemEntity(
                name=str(merged.get("name", "")),
                price=Decimal(str(merged.get("price", "0.00"))),
                veg_non_veg=str(merged.get("veg_non_veg", "VEG")),
                category=str(merged.get("category", "")),
                prep_time_minutes=int(merged.get("prep_time_minutes", 10)),
                description=str(merged.get("description") or ""),
                short_description=raw_short_desc,
                gst_rate_percent=(
                    Decimal(str(merged["gst_rate_percent"]))
                    if merged.get("gst_rate_percent") is not None
                    else None
                ),
                hsn_code=merged.get("hsn_code"),
                inv_product_id=inv_pid,
                is_sold_out=bool(merged.get("is_sold_out", False)),
                is_available=bool(merged.get("is_available", True)),
            )
            return self._menu_repo.upsert_menu_item(
                tenant_id=tenant_id,
                canteen_id=canteen_id,
                item_id=item_id,
                entity=entity,
            )


class DeleteMenuItemUseCase:
    def __init__(self, menu_repo: MenuRepository) -> None:
        self._menu_repo = menu_repo

    def execute(self, *, canteen_id: UUID, item_id: UUID, tenant_id: UUID | None = None) -> None:
        deleted = self._menu_repo.delete_menu_item(
            canteen_id=canteen_id,
            item_id=item_id,
            tenant_id=tenant_id,
        )
        if not deleted:
            raise NotFoundDomainException("Menu item not found.", code="MENU_ITEM_NOT_FOUND")


class GetCanteenScheduleUseCase:
    def __init__(self, canteen_repo: CanteenRepository) -> None:
        self._canteen_repo = canteen_repo

    def execute(self, *, canteen_id: UUID) -> dict[str, Any]:
        row = self._canteen_repo.get_lunch_slot_config(canteen_id)
        if row is not None:
            return {
                **row,
                "max_items_per_order": resolve_max_items_per_order(row.get("max_items_per_order")),
            }
        default_cfg = config_entity_from_row(None)
        return {
            "canteen_id": canteen_id,
            "is_lunch_enabled": default_cfg.is_lunch_enabled,
            "is_sunday_closed": default_cfg.is_sunday_closed,
            "slot_mode": default_cfg.slot_mode,
            "service_start_time": default_cfg.service_start_time,
            "service_end_time": default_cfg.service_end_time,
            "slot_duration_minutes": default_cfg.slot_duration_minutes,
            "custom_slots": list(default_cfg.custom_slots),
            "disabled_slots": list(default_cfg.disabled_slots),
            "slot_capacities": dict(default_cfg.slot_capacities),
            "default_slot_capacity": default_cfg.default_slot_capacity,
            "max_concurrent_orders": default_cfg.max_concurrent_orders,
            "min_notice_minutes": default_cfg.min_notice_minutes,
            "order_cutoff_minutes": default_cfg.order_cutoff_minutes,
            "kitchen_parallelism": default_cfg.kitchen_parallelism,
            "max_items_per_order": default_cfg.max_items_per_order,
        }


class UpdateCanteenScheduleUseCase:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        canteen_repo: CanteenRepository,
    ) -> None:
        self._uow_factory = uow_factory
        self._canteen_repo = canteen_repo

    def execute(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        payload: dict[str, Any],
        partial: bool = False,
    ) -> dict[str, Any]:
        with self._uow_factory():
            existing: dict[str, Any] | None = None
            if partial or "max_items_per_order" not in payload:
                existing = self._canteen_repo.get_lunch_slot_config(canteen_id, for_update=True)
            merged = {**(existing or {}), **payload} if partial else payload

            if "max_items_per_order" in merged:
                raw_max_items = merged["max_items_per_order"]
                if isinstance(raw_max_items, bool) or not isinstance(raw_max_items, int):
                    raise ValidationDomainException(
                        "max_items_per_order must be a positive integer.",
                        code="INVALID_MAX_ITEMS_PER_ORDER",
                    )
                max_items_per_order = raw_max_items
            else:
                max_items_per_order = resolve_max_items_per_order(
                    (existing or {}).get("max_items_per_order")
                )

            config = LunchSlotConfigEntity(
                is_lunch_enabled=bool(merged.get("is_lunch_enabled", True)),
                is_sunday_closed=bool(merged.get("is_sunday_closed", True)),
                slot_mode=str(merged.get("slot_mode", "FIXED")),
                service_start_time=str(merged.get("service_start_time", "11:30")),
                service_end_time=str(merged.get("service_end_time", "15:00")),
                slot_duration_minutes=int(merged.get("slot_duration_minutes", 15)),
                custom_slots=tuple(merged.get("custom_slots") or ()),
                disabled_slots=tuple(merged.get("disabled_slots") or ()),
                slot_capacities={
                    str(k): int(v) for k, v in (merged.get("slot_capacities") or {}).items()
                },
                default_slot_capacity=int(merged.get("default_slot_capacity", 20)),
                max_concurrent_orders=int(merged.get("max_concurrent_orders", 30)),
                min_notice_minutes=int(merged.get("min_notice_minutes", 10)),
                order_cutoff_minutes=int(merged.get("order_cutoff_minutes", 5)),
                kitchen_parallelism=int(merged.get("kitchen_parallelism", 3)),
                max_items_per_order=max_items_per_order,
            )
            return self._canteen_repo.upsert_lunch_slot_config(
                tenant_id=tenant_id,
                canteen_id=canteen_id,
                config=config,
            )


class GetCanteenTaxConfigUseCase:
    def __init__(self, canteen_repo: CanteenRepository) -> None:
        self._canteen_repo = canteen_repo

    def execute(self, *, canteen_id: UUID) -> dict[str, Any]:
        row = self._canteen_repo.get_tax_config(canteen_id)
        if row is not None:
            return row
        return {
            "canteen_id": canteen_id,
            "gst_rate_percent": "0.00",
            "is_tax_inclusive": True,
            "gstin": None,
        }


class UpdateCanteenTaxConfigUseCase:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        canteen_repo: CanteenRepository,
    ) -> None:
        self._uow_factory = uow_factory
        self._canteen_repo = canteen_repo

    def execute(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        gst_rate_percent: Decimal | str | int | float,
        is_tax_inclusive: bool = True,
        gstin: str | None = None,
    ) -> dict[str, Any]:
        entity = CanteenTaxConfigEntity(
            gst_rate_percent=Decimal(str(gst_rate_percent)),
            is_tax_inclusive=is_tax_inclusive,
            gstin=gstin,
        )
        with self._uow_factory():
            return self._canteen_repo.upsert_tax_config(
                tenant_id=tenant_id,
                canteen_id=canteen_id,
                config=entity,
            )
