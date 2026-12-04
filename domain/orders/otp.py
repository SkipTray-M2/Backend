"""Ephemeral 6-digit collection OTP generation, salted HMAC-SHA256 hashing, and cooldown/lockout."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import hashlib
import hmac
import json
import secrets
from uuid import UUID

from domain.common.exceptions import OtpCooldownException, OtpLockedException

OTP_TTL_MINUTES = 5
OTP_MAX_ATTEMPTS = 5
OTP_COOLDOWN_SECONDS = 60


@dataclass(frozen=True)
class GeneratedOtpChallenge:
    otp_code: str
    otp_hash: str
    qr_payload: str
    expires_at: datetime
    resend_available_at: datetime


def generate_otp_code() -> str:
    """Generate a cryptographically random 6-digit zero-padded OTP."""
    return f"{secrets.randbelow(1_000_000):06d}"


def hash_otp(*, secret_key: str, order_id: UUID, otp_code: str, salt: str | None = None) -> str:
    """Compute salted HMAC-SHA256 hash stored as '<salt>$<digest>'."""
    chosen_salt = salt or secrets.token_hex(16)
    message = f"{chosen_salt}:{order_id}:{otp_code}".encode("utf-8")
    digest = hmac.new(secret_key.encode("utf-8"), message, hashlib.sha256).hexdigest()
    return f"{chosen_salt}${digest}"


def verify_otp_hash(*, secret_key: str, order_id: UUID, otp_code: str, stored_hash: str) -> bool:
    """Constant-time verification of an OTP code against stored '<salt>$<digest>'."""
    if "$" not in stored_hash:
        return False
    salt, _ = stored_hash.split("$", 1)
    expected = hash_otp(secret_key=secret_key, order_id=order_id, otp_code=otp_code, salt=salt)
    return hmac.compare_digest(expected, stored_hash)


def build_qr_payload(*, order_id: UUID, otp_code: str, expires_at: datetime) -> str:
    """Build JSON QR payload for canteen counter scanning."""
    return json.dumps(
        {
            "order_id": str(order_id),
            "otp": otp_code,
            "expires_at": expires_at.isoformat(),
        },
        separators=(",", ":"),
    )


def ensure_otp_request_allowed(
    *,
    attempts: int,
    max_attempts: int,
    resend_available_at: datetime | None,
    now_utc: datetime,
    status: str | None = None,
) -> None:
    """Enforce lockout (LOCKED status or 5 attempts) and 60-second resend cooldown."""
    if status == "LOCKED" or attempts >= max_attempts:
        raise OtpLockedException()
    if resend_available_at is not None and resend_available_at > now_utc:
        raise OtpCooldownException(resend_available_at=resend_available_at)


def create_otp_challenge(*, secret_key: str, order_id: UUID, now_utc: datetime) -> GeneratedOtpChallenge:
    """Create a fresh OTP challenge with 5m TTL and 60s resend cooldown."""
    otp_code = generate_otp_code()
    otp_hash = hash_otp(secret_key=secret_key, order_id=order_id, otp_code=otp_code)
    expires_at = now_utc + timedelta(minutes=OTP_TTL_MINUTES)
    resend_available_at = now_utc + timedelta(seconds=OTP_COOLDOWN_SECONDS)
    qr_payload = build_qr_payload(order_id=order_id, otp_code=otp_code, expires_at=expires_at)
    return GeneratedOtpChallenge(
        otp_code=otp_code,
        otp_hash=otp_hash,
        qr_payload=qr_payload,
        expires_at=expires_at,
        resend_available_at=resend_available_at,
    )
