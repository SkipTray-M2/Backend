"""Django ORM repositories for PRD 1B Consumer Favorites and Device Push Registration."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any
from uuid import UUID

from application.accounts.device_use_cases import DeviceRecord
from application.accounts.favorites_use_cases import FavoriteRecord
from infrastructure.persistence.models import (
    PublicCanteen,
    PublicQuickMenuItem,
    PublicUserDevice,
    PublicUserFavorite,
)


def _to_favorite_record(row: PublicUserFavorite) -> FavoriteRecord:
    return FavoriteRecord(
        id=row.id,
        tenant_id=row.tenant_id,
        user_id=row.user_id,
        canteen_id=row.canteen_id,
        favorite_type=row.favorite_type,
        menu_item_id=row.menu_item_id,
        preset_name=row.preset_name,
        preset_items=row.preset_items,
        created_at=row.created_at,
    )


def _to_device_record(row: PublicUserDevice) -> DeviceRecord:
    return DeviceRecord(
        id=row.id,
        tenant_id=row.tenant_id,
        user_id=row.user_id,
        push_token=row.push_token,
        platform=row.platform,
        is_active=bool(row.is_active),
        updated_at=row.updated_at,
    )


class DjangoFavoriteRepository:
    def list_for_user(self, *, user_id: UUID, tenant_id: UUID) -> list[FavoriteRecord]:
        rows = PublicUserFavorite.objects.filter(
            user_id=user_id, tenant_id=tenant_id
        ).order_by("-created_at")
        return [_to_favorite_record(r) for r in rows]

    def get_active_canteen_tenant(self, canteen_id: UUID) -> UUID | None:
        row = PublicCanteen.objects.filter(id=canteen_id, is_active=True).first()
        return row.tenant_id if row is not None else None

    def count_valid_menu_items(
        self, *, canteen_id: UUID, tenant_id: UUID, item_ids: list[UUID]
    ) -> int:
        if not item_ids:
            return 0
        return PublicQuickMenuItem.objects.filter(
            id__in=item_ids,
            canteen_id=canteen_id,
            tenant_id=tenant_id,
        ).count()

    def item_favorite_exists(self, *, user_id: UUID, menu_item_id: UUID) -> bool:
        return PublicUserFavorite.objects.filter(
            user_id=user_id,
            favorite_type="ITEM",
            menu_item_id=menu_item_id,
        ).exists()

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
    ) -> FavoriteRecord:
        row = PublicUserFavorite.objects.create(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            user_id=user_id,
            canteen_id=canteen_id,
            favorite_type=favorite_type,
            menu_item_id=menu_item_id,
            preset_name=preset_name,
            preset_items=preset_items,
        )
        return _to_favorite_record(row)

    def get_by_id(self, favorite_id: UUID) -> FavoriteRecord | None:
        row = PublicUserFavorite.objects.filter(id=favorite_id).first()
        return _to_favorite_record(row) if row is not None else None

    def delete_favorite(self, favorite_id: UUID) -> None:
        PublicUserFavorite.objects.filter(id=favorite_id).delete()


class DjangoDeviceRepository:
    def upsert_device(
        self,
        *,
        tenant_id: UUID,
        user_id: UUID,
        push_token: str,
        platform: str,
        now_utc: datetime,
    ) -> DeviceRecord:
        existing = PublicUserDevice.objects.filter(push_token=push_token).first()
        if existing is not None:
            PublicUserDevice.objects.filter(id=existing.id).update(
                tenant_id=tenant_id,
                user_id=user_id,
                platform=platform,
                is_active=True,
                updated_at=now_utc,
            )
            return _to_device_record(PublicUserDevice.objects.get(id=existing.id))

        created = PublicUserDevice.objects.create(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            user_id=user_id,
            push_token=push_token,
            platform=platform,
            is_active=True,
            updated_at=now_utc,
        )
        return _to_device_record(created)
