"""Pickup OTP generation, salted HMAC-SHA256 verification, and expiry helpers (PRD 1B — Dev 2)."""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

from domain.common.exceptions import ValidationDomainException
from domain.orders.otp import (
    OTP_COOLDOWN_SECONDS,
    OTP_MAX_ATTEMPTS,
    OTP_TTL_MINUTES,
    GeneratedOtpChallenge,
    build_qr_payload,
    create_otp_challenge,
    ensure_otp_request_allowed,
    generate_otp_code,
    hash_otp,
    verify_otp_hash,
)

__all__ = [
    "OTP_COOLDOWN_SECONDS",
    "OTP_MAX_ATTEMPTS",
    "OTP_TTL_MINUTES",
    "GeneratedOtpChallenge",
    "build_qr_payload",
    "create_otp_challenge",
    "create_validated_otp_challenge",
    "ensure_otp_request_allowed",
    "ensure_valid_otp_secret",
    "generate_otp_code",
    "hash_otp",
    "is_otp_expired",
    "verify_otp_hash",
]


def ensure_valid_otp_secret(secret_key: str) -> str:
    """Require a non-empty HMAC secret key before computing OTP hashes."""
    if not isinstance(secret_key, str) or not secret_key.strip():
        raise ValidationDomainException(
            "OTP HMAC secret key must be configured.",
            code="OTP_SECRET_NOT_CONFIGURED",
        )
    return secret_key


def is_otp_expired(*, expires_at: datetime, now_utc: datetime) -> bool:
    """Return True when the OTP expiration deadline has passed."""
    exp = expires_at if expires_at.tzinfo is not None else expires_at.replace(tzinfo=timezone.utc)
    now = now_utc if now_utc.tzinfo is not None else now_utc.replace(tzinfo=timezone.utc)
    return now >= exp


def create_validated_otp_challenge(
    *,
    secret_key: str,
    order_id: UUID,
    now_utc: datetime,
) -> GeneratedOtpChallenge:
    """Validate HMAC secret and delegate fresh 6-digit OTP challenge creation."""
    validated_secret = ensure_valid_otp_secret(secret_key)
    return create_otp_challenge(
        secret_key=validated_secret,
        order_id=order_id,
        now_utc=now_utc,
    )
