"""Application use cases for PRD 1B Consumer Favorites (ITEM and PRESET)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from application.common.uow import UnitOfWork
from domain.accounts.favorites import validate_favorite_payload
from domain.common.exceptions import (
    DomainException,
    ForbiddenDomainException,
    NotFoundDomainException,
    ValidationDomainException,
)


class FavoriteAlreadyExistsException(DomainException):
    def __init__(self) -> None:
        super().__init__(
            "Menu item is already saved in favorites.",
            code="FAVORITE_ALREADY_EXISTS",
            http_status=409,
        )


@dataclass(frozen=True)
class FavoriteRecord:
    id: UUID
    tenant_id: UUID
    user_id: UUID
    canteen_id: UUID
    favorite_type: str
    menu_item_id: UUID | None
    preset_name: str | None
    preset_items: list[dict[str, Any]] | None
    created_at: datetime


class FavoriteRepository(Protocol):
    def list_for_user(
        self, *, user_id: UUID, tenant_id: UUID
    ) -> list[FavoriteRecord]: ...

    def get_active_canteen_tenant(self, canteen_id: UUID) -> UUID | None:
        """Return tenant_id if canteen exists and is_active=True, else None."""

    def count_valid_menu_items(
        self, *, canteen_id: UUID, tenant_id: UUID, item_ids: list[UUID]
    ) -> int: ...

    def item_favorite_exists(self, *, user_id: UUID, menu_item_id: UUID) -> bool: ...

    def create_favorite(
        self,
        *,
        tenant_id: UUID,
        user_id: UUID,
        canteen_id: UUID,
        favorite_type: str,
        menu_item_id: UUID | None,
        preset_name: str | None,
        preset_items: list[dict[str, Any]] | None,
    ) -> FavoriteRecord: ...

    def get_by_id(self, favorite_id: UUID) -> FavoriteRecord | None: ...

    def delete_favorite(self, favorite_id: UUID) -> None: ...


class ListFavoritesUseCase:
    def __init__(self, repo: FavoriteRepository) -> None:
        self._repo = repo

    def execute(self, *, user_id: UUID, tenant_id: UUID) -> list[FavoriteRecord]:
        return self._repo.list_for_user(user_id=user_id, tenant_id=tenant_id)


@dataclass(frozen=True)
class AddFavoriteCommand:
    user_id: UUID
    tenant_id: UUID
    canteen_id: UUID
    favorite_type: str
    menu_item_id: UUID | None = None
    preset_name: str | None = None
    preset_items: list[dict[str, Any]] | None = None


class AddFavoriteUseCase:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        repo: FavoriteRepository,
    ) -> None:
        self._uow_factory = uow_factory
        self._repo = repo

    def execute(self, cmd: AddFavoriteCommand) -> FavoriteRecord:
        fav_type, item_id, preset_name, parsed_preset = validate_favorite_payload(
            favorite_type=cmd.favorite_type,
            menu_item_id=cmd.menu_item_id,
            preset_name=cmd.preset_name,
            preset_items=cmd.preset_items,
        )

        canteen_tenant = self._repo.get_active_canteen_tenant(cmd.canteen_id)
        if canteen_tenant is None:
            raise NotFoundDomainException(
                "Active canteen not found.", code="CANTEEN_NOT_FOUND"
            )
        if canteen_tenant != cmd.tenant_id:
            raise ForbiddenDomainException("Cross-tenant canteen access is forbidden.")

        referenced_ids = (
            [item_id]
            if fav_type == "ITEM" and item_id is not None
            else list({p.menu_item_id for p in (parsed_preset or [])})
        )
        valid_count = self._repo.count_valid_menu_items(
            canteen_id=cmd.canteen_id,
            tenant_id=cmd.tenant_id,
            item_ids=referenced_ids,
        )
        if valid_count != len(referenced_ids):
            raise ValidationDomainException(
                "One or more menu items do not belong to the target canteen.",
                code="INVALID_MENU_ITEM",
            )

        serialized_preset = (
            [
                {"menu_item_id": str(p.menu_item_id), "quantity": p.quantity}
                for p in parsed_preset
            ]
            if parsed_preset is not None
            else None
        )

        with self._uow_factory():
            if (
                fav_type == "ITEM"
                and item_id is not None
                and self._repo.item_favorite_exists(
                    user_id=cmd.user_id, menu_item_id=item_id
                )
            ):
                raise FavoriteAlreadyExistsException()

            return self._repo.create_favorite(
                tenant_id=cmd.tenant_id,
                user_id=cmd.user_id,
                canteen_id=cmd.canteen_id,
                favorite_type=fav_type,
                menu_item_id=item_id,
                preset_name=preset_name,
                preset_items=serialized_preset,
            )


class DeleteFavoriteUseCase:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        repo: FavoriteRepository,
    ) -> None:
        self._uow_factory = uow_factory
        self._repo = repo

    def execute(self, *, favorite_id: UUID, user_id: UUID, tenant_id: UUID) -> None:
        with self._uow_factory():
            existing = self._repo.get_by_id(favorite_id)
            if existing is None:
                raise NotFoundDomainException(
                    "Favorite entry was not found.", code="FAVORITE_NOT_FOUND"
                )
            if existing.user_id != user_id or existing.tenant_id != tenant_id:
                raise ForbiddenDomainException(
                    "You cannot delete another user's favorite."
                )
            self._repo.delete_favorite(favorite_id)
