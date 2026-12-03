"""Super Admin scope bypass and UNI_ADMIN provisioning invariants."""

from __future__ import annotations

import re

from domain.common.exceptions import ForbiddenDomainException, ValidationDomainException

SUPER_ADMIN_ROLE = "SUPER_ADMIN"
UNI_ADMIN_ROLE = "UNI_ADMIN"
CANTEEN_ADMIN_ROLE = "CANTEEN_ADMIN"
_EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def verify_super_admin_access(actor_role: str | None) -> None:
    """Tier 1 Super Admin guard: bypasses single-tenant equality checks for SUPER_ADMIN only."""
    if actor_role != SUPER_ADMIN_ROLE:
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


def validate_uni_admin_inputs(*, email: str, name: str, password: str) -> tuple[str, str]:
    """Validate UNI_ADMIN provisioning inputs and return normalized (email, name)."""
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
