"""TenantSettings Value Object for PRD 4B University Governance."""

from __future__ import annotations

from dataclasses import dataclass
import re
from urllib.parse import urlparse
from zoneinfo import available_timezones

from domain.common.exceptions import InvalidColorFormatException, ValidationDomainException

HEX_COLOR_REGEX = re.compile(r"^#[0-9A-Fa-f]{6}$")
_VALID_TIMEZONES = available_timezones()


@dataclass(frozen=True)
class TenantSettingsVO:
    """Validated university portal branding and regional settings (PRD 4B)."""

    display_name: str
    logo_url: str = ""
    primary_color: str = "#1B365D"
    timezone: str = "Asia/Kolkata"

    def __post_init__(self) -> None:
        cleaned_display = (self.display_name or "").strip()
        if not cleaned_display or len(cleaned_display) > 120:
            raise ValidationDomainException(
                "Display name must be between 1 and 120 characters.",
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
            raise InvalidColorFormatException(
                "Primary color must be a 6-digit hex code (e.g., #4F46E5)."
            )
        object.__setattr__(self, "primary_color", cleaned_color.upper())

        cleaned_tz = (self.timezone or "Asia/Kolkata").strip()
        if cleaned_tz not in _VALID_TIMEZONES:
            raise ValidationDomainException(
                f"'{cleaned_tz}' is not a valid IANA timezone.",
                code="INVALID_TIMEZONE",
            )
        object.__setattr__(self, "timezone", cleaned_tz)
