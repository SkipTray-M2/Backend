"""Domain invariants for consumer favorites and push device registration."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from domain.common.exceptions import ValidationDomainException

VALID_FAVORITE_TYPES = frozenset({"ITEM", "PRESET"})
VALID_DEVICE_PLATFORMS = frozenset({"IOS", "ANDROID"})
MAX_PRESET_NAME_LENGTH = 80


@dataclass(frozen=True)
class PresetItemSpec:
    menu_item_id: UUID
    quantity: int


def validate_favorite_payload(
    *,
    favorite_type: str,
    menu_item_id: UUID | None,
    preset_name: str | None,
    preset_items: list[dict[str, Any]] | None,
) -> tuple[str, UUID | None, str | None, list[PresetItemSpec] | None]:
    normalized_type = (favorite_type or "").strip().upper()
    if normalized_type not in VALID_FAVORITE_TYPES:
        raise ValidationDomainException(
            "favorite_type must be ITEM or PRESET.",
            code="INVALID_FAVORITE_TYPE",
        )

    if normalized_type == "ITEM":
        if menu_item_id is None:
            raise ValidationDomainException(
                "menu_item_id is required when favorite_type is ITEM.",
                code="MISSING_MENU_ITEM_ID",
            )
        if preset_items is not None:
            raise ValidationDomainException(
                "preset_items must not be set when favorite_type is ITEM.",
                code="INVALID_PRESET_ITEMS",
            )
        return normalized_type, menu_item_id, None, None

    cleaned_name = (preset_name or "").strip()
    if not cleaned_name or len(cleaned_name) > MAX_PRESET_NAME_LENGTH:
        raise ValidationDomainException(
            f"preset_name must be between 1 and {MAX_PRESET_NAME_LENGTH} characters.",
            code="INVALID_PRESET_NAME",
        )
    if not preset_items or not isinstance(preset_items, list):
        raise ValidationDomainException(
            "preset_items must be a non-empty list when favorite_type is PRESET.",
            code="EMPTY_PRESET_ITEMS",
        )

    parsed_items: list[PresetItemSpec] = []
    for entry in preset_items:
        if not isinstance(entry, dict):
            raise ValidationDomainException(
                "Each preset item must be an object with menu_item_id and quantity.",
                code="INVALID_PRESET_ITEM",
            )
        try:
            item_uuid = UUID(str(entry.get("menu_item_id", "")))
        except (TypeError, ValueError) as exc:
            raise ValidationDomainException(
                "Invalid menu_item_id inside preset_items.",
                code="INVALID_PRESET_ITEM",
            ) from exc
        raw_qty = entry.get("quantity", 1)
        if isinstance(raw_qty, bool) or not isinstance(raw_qty, int) or raw_qty <= 0:
            raise ValidationDomainException(
                "Preset item quantity must be a positive integer.",
                code="INVALID_PRESET_QUANTITY",
            )
        parsed_items.append(PresetItemSpec(menu_item_id=item_uuid, quantity=raw_qty))

    return normalized_type, None, cleaned_name, parsed_items


def validate_device_registration(*, push_token: str, platform: str) -> tuple[str, str]:
    cleaned_token = (push_token or "").strip()
    if not cleaned_token:
        raise ValidationDomainException(
            "push_token must not be blank.",
            code="INVALID_PUSH_TOKEN",
        )
    normalized_platform = (platform or "").strip().upper()
    if normalized_platform not in VALID_DEVICE_PLATFORMS:
        raise ValidationDomainException(
            "platform must be IOS or ANDROID.",
            code="INVALID_PLATFORM",
        )
    return cleaned_token, normalized_platform
