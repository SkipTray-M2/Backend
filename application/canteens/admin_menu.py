"""Application use cases for PRD 3B Canteen Menu Management."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from application.common.uow import UnitOfWork
from domain.canteens.menu_rules import validate_menu_item_fields
from domain.common.exceptions import (
    ForbiddenDomainException,
    NotFoundDomainException,
    ValidationDomainException,
)


@dataclass(frozen=True)
class AdminActor:
    user_id: UUID
    tenant_id: UUID
    canteen_id: UUID | None
    role: str
    ip_address: str | None = None


@dataclass(frozen=True)
class MenuItemRecord:
    id: UUID
    tenant_id: UUID
    canteen_id: UUID
    name: str
    veg_non_veg: str
    is_sold_out: bool
    price: Decimal
    prep_time_minutes: int
    category: str
    gst_rate_percent: Decimal | None
    hsn_code: str
    is_special: bool
    special_tag: str | None
    special_expires_at: datetime | None
    inv_product_id: UUID | None
    created_at: datetime
    updated_at: datetime


class RealtimeMenuBroadcaster(Protocol):
    def broadcast_menu_change(
        self, *, canteen_id: UUID, item_id: UUID, event: str
    ) -> None: ...


class CanteenAdminMenuRepository(Protocol):
    def list_items(
        self, *, tenant_id: UUID, canteen_id: UUID
    ) -> list[MenuItemRecord]: ...

    def get_item(self, item_id: UUID) -> MenuItemRecord | None: ...

    def inv_product_exists_in_canteen(
        self, *, product_id: UUID, tenant_id: UUID, canteen_id: UUID
    ) -> bool: ...

    def create_item(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        name: str,
        price: Decimal,
        veg_non_veg: str,
        category: str,
        prep_time_minutes: int,
        gst_rate_percent: Decimal | None,
        hsn_code: str,
        inv_product_id: UUID | None,
        is_sold_out: bool,
    ) -> MenuItemRecord: ...

    def update_item(
        self,
        *,
        item_id: UUID,
        name: str,
        price: Decimal,
        veg_non_veg: str,
        category: str,
        prep_time_minutes: int,
        gst_rate_percent: Decimal | None,
        hsn_code: str,
        inv_product_id: UUID | None,
        is_sold_out: bool,
        now_utc: datetime,
    ) -> MenuItemRecord: ...

    def delete_item(self, item_id: UUID) -> None: ...


def assert_canteen_admin_scope(actor: AdminActor, canteen_id: UUID) -> None:
    if (
        actor.role != "CANTEEN_ADMIN"
        or actor.canteen_id is None
        or actor.canteen_id != canteen_id
    ):
        raise ForbiddenDomainException(
            "Cross-canteen administration access is forbidden."
        )


class ListCanteenMenuItems:
    def __init__(self, repo: CanteenAdminMenuRepository) -> None:
        self._repo = repo

    def execute(self, *, actor: AdminActor, canteen_id: UUID) -> list[MenuItemRecord]:
        assert_canteen_admin_scope(actor, canteen_id)
        return self._repo.list_items(tenant_id=actor.tenant_id, canteen_id=canteen_id)


@dataclass(frozen=True)
class UpsertMenuItemCommand:
    actor: AdminActor
    canteen_id: UUID
    item_id: UUID | None = None
    name: str | None = None
    price: Decimal | str | int | float | None = None
    veg_non_veg: str | None = None
    category: str | None = None
    prep_time_minutes: int | None = None
    gst_rate_percent: Decimal | str | int | float | None = None
    hsn_code: str | None = None
    inv_product_id: UUID | None = None
    is_sold_out: bool | None = None
    inv_product_id_provided: bool = False
    gst_rate_provided: bool = False


class UpsertMenuItem:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        repo: CanteenAdminMenuRepository,
        broadcaster: RealtimeMenuBroadcaster | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._repo = repo
        self._broadcaster = broadcaster
        self._clock = clock or (lambda: datetime.now(UTC))

    def execute(self, cmd: UpsertMenuItemCommand) -> MenuItemRecord:
        assert_canteen_admin_scope(cmd.actor, cmd.canteen_id)
        now_utc = self._clock()
        if now_utc.tzinfo is None:
            now_utc = now_utc.replace(tzinfo=UTC)

        with self._uow_factory():
            if cmd.item_id is None:
                validated = validate_menu_item_fields(
                    name=cmd.name or "",
                    price=cmd.price if cmd.price is not None else Decimal("0.00"),
                    veg_non_veg=cmd.veg_non_veg or "VEG",
                    category=cmd.category or "Meals",
                    prep_time_minutes=(
                        cmd.prep_time_minutes
                        if cmd.prep_time_minutes is not None
                        else 10
                    ),
                    gst_rate_percent=cmd.gst_rate_percent,
                    hsn_code=cmd.hsn_code or "996331",
                )
                if (
                    cmd.inv_product_id is not None
                    and not self._repo.inv_product_exists_in_canteen(
                        product_id=cmd.inv_product_id,
                        tenant_id=cmd.actor.tenant_id,
                        canteen_id=cmd.canteen_id,
                    )
                ):
                    raise ValidationDomainException(
                        "Linked inventory product was not found in this canteen.",
                        code="INVALID_INV_PRODUCT",
                    )
                record = self._repo.create_item(
                    tenant_id=cmd.actor.tenant_id,
                    canteen_id=cmd.canteen_id,
                    name=validated.name,
                    price=validated.price,
                    veg_non_veg=validated.veg_non_veg,
                    category=validated.category,
                    prep_time_minutes=validated.prep_time_minutes,
                    gst_rate_percent=validated.gst_rate_percent,
                    hsn_code=validated.hsn_code,
                    inv_product_id=cmd.inv_product_id,
                    is_sold_out=bool(cmd.is_sold_out)
                    if cmd.is_sold_out is not None
                    else False,
                )
                event_name = "INSERT"
            else:
                existing = self._repo.get_item(cmd.item_id)
                if existing is None:
                    raise NotFoundDomainException(
                        "Menu item not found.", code="MENU_ITEM_NOT_FOUND"
                    )
                if (
                    existing.tenant_id != cmd.actor.tenant_id
                    or existing.canteen_id != cmd.canteen_id
                ):
                    raise ForbiddenDomainException(
                        "Cross-canteen menu access is forbidden."
                    )

                resolved_gst = (
                    cmd.gst_rate_percent
                    if cmd.gst_rate_provided
                    else existing.gst_rate_percent
                )
                resolved_inv_id = (
                    cmd.inv_product_id
                    if cmd.inv_product_id_provided
                    else existing.inv_product_id
                )
                if (
                    resolved_inv_id is not None
                    and not self._repo.inv_product_exists_in_canteen(
                        product_id=resolved_inv_id,
                        tenant_id=cmd.actor.tenant_id,
                        canteen_id=cmd.canteen_id,
                    )
                ):
                    raise ValidationDomainException(
                        "Linked inventory product was not found in this canteen.",
                        code="INVALID_INV_PRODUCT",
                    )

                validated = validate_menu_item_fields(
                    name=cmd.name if cmd.name is not None else existing.name,
                    price=cmd.price if cmd.price is not None else existing.price,
                    veg_non_veg=(
                        cmd.veg_non_veg
                        if cmd.veg_non_veg is not None
                        else existing.veg_non_veg
                    ),
                    category=cmd.category
                    if cmd.category is not None
                    else existing.category,
                    prep_time_minutes=(
                        cmd.prep_time_minutes
                        if cmd.prep_time_minutes is not None
                        else existing.prep_time_minutes
                    ),
                    gst_rate_percent=resolved_gst,
                    hsn_code=cmd.hsn_code
                    if cmd.hsn_code is not None
                    else existing.hsn_code,
                )
                record = self._repo.update_item(
                    item_id=existing.id,
                    name=validated.name,
                    price=validated.price,
                    veg_non_veg=validated.veg_non_veg,
                    category=validated.category,
                    prep_time_minutes=validated.prep_time_minutes,
                    gst_rate_percent=validated.gst_rate_percent,
                    hsn_code=validated.hsn_code,
                    inv_product_id=resolved_inv_id,
                    is_sold_out=(
                        cmd.is_sold_out
                        if cmd.is_sold_out is not None
                        else existing.is_sold_out
                    ),
                    now_utc=now_utc,
                )
                event_name = "UPDATE"

        if self._broadcaster is not None:
            self._broadcaster.broadcast_menu_change(
                canteen_id=cmd.canteen_id, item_id=record.id, event=event_name
            )
        return record


class DeleteMenuItem:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        repo: CanteenAdminMenuRepository,
        broadcaster: RealtimeMenuBroadcaster | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._repo = repo
        self._broadcaster = broadcaster

    def execute(self, *, actor: AdminActor, canteen_id: UUID, item_id: UUID) -> None:
        assert_canteen_admin_scope(actor, canteen_id)
        with self._uow_factory():
            existing = self._repo.get_item(item_id)
            if existing is None:
                raise NotFoundDomainException(
                    "Menu item not found.", code="MENU_ITEM_NOT_FOUND"
                )
            if (
                existing.tenant_id != actor.tenant_id
                or existing.canteen_id != canteen_id
            ):
                raise ForbiddenDomainException(
                    "Cross-canteen menu access is forbidden."
                )
            self._repo.delete_item(item_id)

        if self._broadcaster is not None:
            self._broadcaster.broadcast_menu_change(
                canteen_id=canteen_id, item_id=item_id, event="DELETE"
            )
