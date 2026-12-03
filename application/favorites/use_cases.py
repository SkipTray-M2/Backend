"""Consumer favorites use cases (PRD 1B)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from application.ports import CanteenRepository, FavoriteRepository, MenuRepository
from domain.accounts.policies import validate_favorite_invariants
from domain.common.exceptions import NotFoundDomainException, ValidationDomainException


class ListFavoritesUseCase:
    def __init__(self, favorite_repo: FavoriteRepository) -> None:
        self._favorite_repo = favorite_repo

    def execute(self, *, tenant_id: UUID, user_id: UUID) -> list[dict[str, Any]]:
        return self._favorite_repo.list_favorites(tenant_id=tenant_id, user_id=user_id)


class AddFavoriteUseCase:
    def __init__(
        self,
        favorite_repo: FavoriteRepository,
        canteen_repo: CanteenRepository,
        menu_repo: MenuRepository,
    ) -> None:
        self._favorite_repo = favorite_repo
        self._canteen_repo = canteen_repo
        self._menu_repo = menu_repo

    def execute(
        self,
        *,
        tenant_id: UUID,
        user_id: UUID,
        favorite_type: str,
        canteen_id: UUID,
        menu_item_id: UUID | None = None,
        preset_name: str | None = None,
        preset_items: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        canteen = self._canteen_repo.get_canteen(canteen_id)
        if canteen is None:
            raise NotFoundDomainException("Canteen not found.", code="CANTEEN_NOT_FOUND")

        normalized_type = validate_favorite_invariants(
            favorite_type=favorite_type,
            canteen_is_active=bool(canteen["is_active"]),
            canteen_tenant_id=canteen["tenant_id"],
            actor_tenant_id=tenant_id,
            menu_item_id=menu_item_id,
            preset_name=preset_name,
            preset_items=preset_items,
        )

        if normalized_type == "ITEM" and menu_item_id is not None:
            items = self._menu_repo.get_menu_items_by_ids([menu_item_id])
            if not items or items[0]["canteen_id"] != canteen_id:
                raise ValidationDomainException(
                    "menu_item_id does not belong to the specified canteen.",
                    code="INVALID_MENU_ITEM",
                )

        return self._favorite_repo.create_favorite(
            tenant_id=tenant_id,
            user_id=user_id,
            favorite_type=normalized_type,
            canteen_id=canteen_id,
            menu_item_id=menu_item_id,
            preset_name=preset_name.strip() if preset_name else None,
            preset_items=preset_items,
        )


class DeleteFavoriteUseCase:
    def __init__(self, favorite_repo: FavoriteRepository) -> None:
        self._favorite_repo = favorite_repo

    def execute(self, *, user_id: UUID, favorite_id: UUID) -> None:
        deleted = self._favorite_repo.delete_favorite(favorite_id=favorite_id, user_id=user_id)
        if not deleted:
            raise NotFoundDomainException("Favorite not found.", code="FAVORITE_NOT_FOUND")
