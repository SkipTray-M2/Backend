"""Tenant and TenantSettings domain entities, constraints, and cascade deletion guard."""

from __future__ import annotations

from dataclasses import dataclass
import re
from urllib.parse import urlparse
from zoneinfo import available_timezones

from domain.common.exceptions import ActiveOrdersExistException, ValidationDomainException

TENANT_SLUG_REGEX = re.compile(r"^[a-z0-9][a-z0-9\-]{1,38}[a-z0-9]$")
HEX_COLOR_REGEX = re.compile(r"^#[0-9A-Fa-f]{6}$")
ACTIVE_ORDER_STATUSES: tuple[str, ...] = ("PLACED", "ACCEPTED", "PREPARING", "READY")
_VALID_TIMEZONES = available_timezones()


def validate_tenant_slug(slug: str) -> str:
    """Validate and normalize a tenant slug against public.tenants CHECK constraint."""
    normalized = (slug or "").strip().lower()
    if not TENANT_SLUG_REGEX.fullmatch(normalized):
        raise ValidationDomainException(
            "Slug must be 3-40 characters of lowercase letters, digits, and internal hyphens.",
            code="INVALID_SLUG",
        )
    return normalized


def validate_tenant_name(name: str) -> str:
    """Validate a university tenant legal/official name."""
    cleaned = (name or "").strip()
    if not cleaned or len(cleaned) > 150:
        raise ValidationDomainException(
            "Tenant name must be between 1 and 150 characters.",
            code="INVALID_NAME",
        )
    return cleaned


@dataclass(frozen=True)
class TenantSettingsEntity:
    """Validated white-label branding and regional settings for a tenant."""

    display_name: str
    logo_url: str = ""
    primary_color: str = "#1B365D"
    timezone: str = "Asia/Kolkata"

    def __post_init__(self) -> None:
        cleaned_display = (self.display_name or "").strip()
        if not cleaned_display or len(cleaned_display) > 150:
            raise ValidationDomainException(
                "Display name must be between 1 and 150 characters.",
                code="INVALID_DISPLAY_NAME",
            )
        object.__setattr__(self, "display_name", cleaned_display)

        cleaned_logo = (self.logo_url or "").strip()
        if cleaned_logo:
            parsed = urlparse(cleaned_logo)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                raise ValidationDomainException(
                    "Logo URL must be a valid http:// or https:// URL.",
                    code="INVALID_LOGO_URL",
                )
        object.__setattr__(self, "logo_url", cleaned_logo)

        cleaned_color = (self.primary_color or "").strip()
        if not HEX_COLOR_REGEX.fullmatch(cleaned_color):
            raise ValidationDomainException(
                "Primary color must be a 6-digit hex code (e.g., #4F46E5).",
                code="INVALID_PRIMARY_COLOR",
            )
        object.__setattr__(self, "primary_color", cleaned_color.upper())

        cleaned_tz = (self.timezone or "Asia/Kolkata").strip()
        if cleaned_tz not in _VALID_TIMEZONES:
            raise ValidationDomainException(
                f"'{cleaned_tz}' is not a valid IANA timezone.",
                code="INVALID_TIMEZONE",
            )
        object.__setattr__(self, "timezone", cleaned_tz)


@dataclass(frozen=True)
class TenantEntity:
    """Validated root tenant aggregate."""

    name: str
    slug: str
    is_active: bool = True

    def __post_init__(self) -> None:
        object.__setattr__(self, "name", validate_tenant_name(self.name))
        object.__setattr__(self, "slug", validate_tenant_slug(self.slug))


def ensure_no_active_orders(active_count: int) -> None:
    """Guard preventing cascade tenant deletion while any canteen has open orders."""
    if active_count > 0:
        raise ActiveOrdersExistException(active_count)
