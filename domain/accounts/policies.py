"""Account roles, provisioning invariants, strike policy, and favorite invariants."""

from __future__ import annotations

from datetime import datetime, timedelta
import re
import secrets
import string
from typing import Any
from uuid import UUID

from domain.common.exceptions import (
    ForbiddenDomainException,
    UserSuspendedException,
    ValidationDomainException,
)

SUPER_ADMIN_ROLE = "SUPER_ADMIN"
UNI_ADMIN_ROLE = "UNI_ADMIN"
CANTEEN_ADMIN_ROLE = "CANTEEN_ADMIN"
STAFF_ROLE = "STAFF"
STUDENT_ROLE = "STUDENT"
TEACHER_ROLE = "TEACHER"
CONSUMER_ROLES: frozenset[str] = frozenset({STUDENT_ROLE, TEACHER_ROLE})

FAVORITE_TYPES: frozenset[str] = frozenset({"ITEM", "PRESET"})
DEVICE_PLATFORMS: frozenset[str] = frozenset({"IOS", "ANDROID"})
_EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def verify_super_admin_access(
    actor_role: str | None,
    *,
    must_change_password: bool = False,
) -> None:
    """Tier 1 Super Admin guard: allows only SUPER_ADMIN with completed password setup."""
    if actor_role != SUPER_ADMIN_ROLE or must_change_password:
        raise ForbiddenDomainException("Platform access restricted to SUPER_ADMIN.")


def verify_uni_admin_access(actor_role: str | None) -> None:
    """Tier 2 University Admin guard."""
    if actor_role != UNI_ADMIN_ROLE:
        raise ForbiddenDomainException("Governance access restricted to UNI_ADMIN.")


def validate_password_strength(password: str) -> str:
    """Ensure password meets minimum length and non-whitespace policy."""
    if not password or len(password) < 8 or not password.strip():
        raise ValidationDomainException(
            "Password must be at least 8 non-whitespace characters long.",
            code="WEAK_PASSWORD",
        )
    return password


def _validate_account_credentials(*, email: str, name: str, password: str) -> tuple[str, str]:
    normalized_email = (email or "").strip().lower()
    if not _EMAIL_REGEX.fullmatch(normalized_email) or len(normalized_email) > 254:
        raise ValidationDomainException("Provide a valid institutional email address.", code="INVALID_EMAIL")

    cleaned_name = (name or "").strip()
    if not cleaned_name or len(cleaned_name) > 150:
        raise ValidationDomainException("Name must be between 1 and 150 characters.", code="INVALID_NAME")

    if not password or len(password) < 8:
        raise ValidationDomainException(
            "Temporary password must be at least 8 characters long.",
            code="WEAK_PASSWORD",
        )
    return normalized_email, cleaned_name


def generate_temporary_password(length: int = 16) -> str:
    """Generate a cryptographically strong temporary password meeting complexity rules."""
    target_len = max(12, length)
    upper = string.ascii_uppercase
    lower = string.ascii_lowercase
    digits = string.digits
    symbols = "!@#$%^&*-_"
    pool = upper + lower + digits + symbols
    chars = [
        secrets.choice(upper),
        secrets.choice(lower),
        secrets.choice(digits),
        secrets.choice(symbols),
        *[secrets.choice(pool) for _ in range(target_len - 4)],
    ]
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


def validate_uni_admin_inputs(*, email: str, name: str, password: str) -> tuple[str, str]:
    """Validate UNI_ADMIN provisioning inputs and return normalized (email, name)."""
    return _validate_account_credentials(email=email, name=name, password=password)


def validate_staff_inputs(
    *,
    email: str,
    name: str,
    password: str,
    id_number: str | None = None,
) -> tuple[str, str, str | None]:
    """Validate canteen STAFF provisioning inputs and return normalized (email, name, id_number)."""
    normalized_email, cleaned_name = _validate_account_credentials(
        email=email,
        name=name,
        password=password,
    )
    cleaned_id: str | None = None
    if id_number is not None:
        stripped = id_number.strip()
        if stripped:
            if len(stripped) > 64:
                raise ValidationDomainException(
                    "ID number must be at most 64 characters.",
                    code="INVALID_ID_NUMBER",
                )
            cleaned_id = stripped
    return normalized_email, cleaned_name, cleaned_id


class StrikePolicy:
    """Consumer no-show strike evaluation and 3-strike 7-day suspension policy."""

    SUSPENSION_THRESHOLD = 3
    SUSPENSION_DAYS = 7

    @classmethod
    def ensure_not_suspended(
        cls,
        *,
        strike_count: int,
        suspended_until: datetime | None,
        now_utc: datetime,
    ) -> None:
        if (suspended_until is not None and suspended_until > now_utc) or (
            strike_count >= cls.SUSPENSION_THRESHOLD
        ):
            raise UserSuspendedException(
                strike_count=strike_count,
                suspended_until=suspended_until,
            )

    @classmethod
    def apply_no_show_strike(
        cls,
        *,
        strike_count: int,
        suspended_until: datetime | None,
        now_utc: datetime,
    ) -> tuple[int, datetime | None]:
        new_count = strike_count + 1
        new_suspended_until = suspended_until
        if new_count >= cls.SUSPENSION_THRESHOLD:
            new_suspended_until = now_utc + timedelta(days=cls.SUSPENSION_DAYS)
        return new_count, new_suspended_until


def validate_favorite_invariants(
    *,
    favorite_type: str,
    canteen_is_active: bool,
    canteen_tenant_id: UUID,
    actor_tenant_id: UUID,
    menu_item_id: UUID | None = None,
    preset_name: str | None = None,
    preset_items: list[dict[str, Any]] | None = None,
) -> str:
    """Validate consumer favorite invariants against tenant, canteen status, and type."""
    normalized_type = (favorite_type or "").strip().upper()
    if normalized_type not in FAVORITE_TYPES:
        raise ValidationDomainException(
            "favorite_type must be ITEM or PRESET.",
            code="INVALID_FAVORITE_TYPE",
        )

    if canteen_tenant_id != actor_tenant_id or not canteen_is_active:
        raise ValidationDomainException(
            "Favorites must reference an active canteen within your university tenant.",
            code="INVALID_CANTEEN",
        )

    if normalized_type == "ITEM" and menu_item_id is None:
        raise ValidationDomainException(
            "menu_item_id is required when favorite_type is ITEM.",
            code="MISSING_MENU_ITEM",
        )

    if normalized_type == "PRESET":
        cleaned_preset = (preset_name or "").strip()
        if not cleaned_preset or len(cleaned_preset) > 80:
            raise ValidationDomainException(
                "preset_name is required (1-80 chars) when favorite_type is PRESET.",
                code="INVALID_PRESET_NAME",
            )
        if not preset_items:
            raise ValidationDomainException(
                "preset_items must be non-empty when favorite_type is PRESET.",
                code="EMPTY_PRESET_ITEMS",
            )
        for item in preset_items:
            if not isinstance(item, dict) or not item.get("menu_item_id"):
                raise ValidationDomainException(
                    "Each preset item must include menu_item_id.",
                    code="INVALID_PRESET_ITEMS",
                )
            qty = item.get("quantity", 1)
            if not isinstance(qty, int) or qty < 1:
                raise ValidationDomainException(
                    "Each preset item quantity must be a positive integer.",
                    code="INVALID_PRESET_ITEMS",
                )

    return normalized_type
