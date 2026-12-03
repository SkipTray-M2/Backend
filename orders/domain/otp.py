"""Pure domain salted HMAC-SHA256 OTP hashing and verification."""

import hashlib
import hmac
import secrets
from datetime import datetime

from orders.domain.exceptions import (
    InvalidOTPException,
    OTPExpiredException,
    OTPLockedException,
)


def hash_otp(otp_code: str, salt: str | None = None) -> str:
    """Create a salted HMAC-SHA256 digest in `salt$digest` format."""
    chosen_salt = salt or secrets.token_hex(16)
    digest = hmac.new(
        chosen_salt.encode("utf-8"),
        otp_code.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"{chosen_salt}${digest}"


def verify_otp_digest(otp_code: str, stored_hash: str) -> bool:
    """Verify a candidate OTP against `salt$digest` using constant-time comparison."""
    if "$" not in stored_hash:
        return False
    salt, expected_digest = stored_hash.split("$", 1)
    candidate_digest = hmac.new(
        salt.encode("utf-8"),
        otp_code.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(candidate_digest, expected_digest)


def validate_challenge_state(
    *,
    status: str,
    attempts: int,
    max_attempts: int,
    expires_at: datetime,
    now_utc: datetime,
) -> None:
    """Validate that an OTP challenge is active, unlocked, and unexpired."""
    if status == "LOCKED" or attempts >= max_attempts:
        raise OTPLockedException("OTP challenge is locked due to too many failed attempts.")
    if status != "ACTIVE":
        raise InvalidOTPException(f"OTP challenge is not active (status={status}).")
    if now_utc > expires_at:
        raise OTPExpiredException("OTP challenge has expired.")
