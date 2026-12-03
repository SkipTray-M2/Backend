"""Managed Favorites & Multi-Item Meal Presets use cases (PRD 1B — Dev 2)."""

from __future__ import annotations

from typing import Any, Callable
from uuid import UUID

from application.common.uow import UnitOfWork
from application.favorites.use_cases import (
    AddFavoriteUseCase,
    DeleteFavoriteUseCase,
    ListFavoritesUseCase,
)
from application.ports import CanteenRepository, FavoriteRepository, MenuRepository
from domain.common.exceptions import (
    ConflictDomainException,
    ForbiddenDomainException,
    NotFoundDomainException,
    ValidationDomainException,
)

__all__ = [
    "CreateFavoriteUseCase",
    "ListFavoritesUseCase",
    "RemoveFavoriteUseCase",
]


class CreateFavoriteUseCase:
    """Create an ITEM favorite or multi-item PRESET inside a Unit of Work."""

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        favorite_repo: FavoriteRepository,
        canteen_repo: CanteenRepository,
        menu_repo: MenuRepository,
    ) -> None:
        self._uow_factory = uow_factory
        self._favorite_repo = favorite_repo
        self._menu_repo = menu_repo
        self._delegate = AddFavoriteUseCase(favorite_repo, canteen_repo, menu_repo)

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
        normalized_type = (favorite_type or "").strip().upper()
        cleaned_preset_name = preset_name.strip() if isinstance(preset_name, str) else preset_name

        if normalized_type == "ITEM":
            if cleaned_preset_name or preset_items:
                raise ValidationDomainException(
                    "preset_name and preset_items are not allowed when favorite_type is ITEM.",
                    code="INVALID_FAVORITE_FIELDS",
                )
            normalized_preset_items = None
            cleaned_preset_name = None
        elif normalized_type == "PRESET":
            if menu_item_id is not None:
                raise ValidationDomainException(
                    "menu_item_id is not allowed when favorite_type is PRESET.",
                    code="INVALID_FAVORITE_FIELDS",
                )
            normalized_preset_items = self._normalize_preset_items(preset_items)
        else:
            normalized_preset_items = preset_items

        with self._uow_factory():
            if normalized_type == "ITEM" and menu_item_id is not None:
                existing = self._favorite_repo.list_favorites(tenant_id=tenant_id, user_id=user_id)
                if any(
                    fav.get("favorite_type") == "ITEM" and fav.get("menu_item_id") == menu_item_id
                    for fav in existing
                ):
                    raise ConflictDomainException(
                        "Menu item is already saved in your favorites.",
                        code="FAVORITE_ALREADY_EXISTS",
                    )

            if normalized_type == "PRESET" and normalized_preset_items:
                self._validate_preset_menu_items(
                    tenant_id=tenant_id,
                    canteen_id=canteen_id,
                    preset_items=normalized_preset_items,
                )

            return self._delegate.execute(
                tenant_id=tenant_id,
                user_id=user_id,
                favorite_type=favorite_type,
                canteen_id=canteen_id,
                menu_item_id=menu_item_id,
                preset_name=cleaned_preset_name,
                preset_items=normalized_preset_items,
            )

    @staticmethod
    def _normalize_preset_items(
        preset_items: list[dict[str, Any]] | None,
    ) -> list[dict[str, Any]] | None:
        if not preset_items:
            return preset_items
        normalized: list[dict[str, Any]] = []
        seen_ids: set[UUID] = set()
        for entry in preset_items:
            if not isinstance(entry, dict) or not entry.get("menu_item_id"):
                raise ValidationDomainException(
                    "Each preset item must include menu_item_id.",
                    code="INVALID_PRESET_ITEMS",
                )
            try:
                mid = (
                    entry["menu_item_id"]
                    if isinstance(entry["menu_item_id"], UUID)
                    else UUID(str(entry["menu_item_id"]).strip())
                )
            except (TypeError, ValueError) as exc:
                raise ValidationDomainException(
                    "Each preset item menu_item_id must be a valid UUID.",
                    code="INVALID_PRESET_ITEMS",
                ) from exc

            if mid in seen_ids:
                raise ValidationDomainException(
                    "Duplicate menu_item_id entries in preset_items are not allowed.",
                    code="INVALID_PRESET_ITEMS",
                )
            seen_ids.add(mid)

            qty = entry.get("quantity", 1)
            if isinstance(qty, bool) or not isinstance(qty, int) or qty < 1:
                raise ValidationDomainException(
                    "Each preset item quantity must be a positive integer.",
                    code="INVALID_PRESET_ITEMS",
                )
            normalized.append({"menu_item_id": mid, "quantity": qty})
        return normalized

    def _validate_preset_menu_items(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        preset_items: list[dict[str, Any]],
    ) -> None:
        unique_ids = list({item["menu_item_id"] for item in preset_items})
        found_items = self._menu_repo.get_menu_items_by_ids(unique_ids)
        by_id = {item["id"]: item for item in found_items}
        if len(by_id) != len(unique_ids):
            raise ValidationDomainException(
                "One or more preset menu_item_ids were not found.",
                code="INVALID_MENU_ITEM",
            )
        for mid in unique_ids:
            menu_item = by_id[mid]
            if menu_item["canteen_id"] != canteen_id or menu_item.get("tenant_id") != tenant_id:
                raise ValidationDomainException(
                    "All preset menu items must belong to the specified active canteen.",
                    code="INVALID_MENU_ITEM",
                )


class RemoveFavoriteUseCase:
    """Delete a consumer favorite or meal preset with tenant isolation inside a Unit of Work."""

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        favorite_repo: FavoriteRepository,
    ) -> None:
        self._uow_factory = uow_factory
        self._favorite_repo = favorite_repo
        self._delegate = DeleteFavoriteUseCase(favorite_repo)

    def execute(self, *, tenant_id: UUID, user_id: UUID, favorite_id: UUID) -> None:
        with self._uow_factory():
            favorite = self._favorite_repo.get_favorite_by_id(
                favorite_id=favorite_id,
                user_id=user_id,
            )
            if favorite is None:
                raise NotFoundDomainException("Favorite not found.", code="FAVORITE_NOT_FOUND")
            if favorite.get("tenant_id") != tenant_id:
                raise ForbiddenDomainException(
                    "Cannot delete a favorite belonging to another tenant."
                )
            self._delegate.execute(user_id=user_id, favorite_id=favorite_id)
