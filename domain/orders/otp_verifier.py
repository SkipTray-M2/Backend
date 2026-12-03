"""Constant-time cryptographic OTP verification for counter handover."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from uuid import UUID


def generate_otp_and_hash(
    secret_key: str | bytes,
    *,
    order_id: UUID | str,
) -> tuple[str, str]:
    """
    Generate a 6-digit zero-padded OTP using CSPRNG and return
    `(otp_code, f"{salt}${hmac_sha256}")`.
    """
    otp_code = f"{secrets.randbelow(1_000_000):06d}"
    salt = secrets.token_hex(16)
    digest = compute_otp_digest(
        secret_key,
        salt=salt,
        order_id=order_id,
        otp_code=otp_code,
    )
    return otp_code, f"{salt}${digest}"


def compute_otp_digest(
    secret_key: str | bytes,
    *,
    salt: str,
    order_id: UUID | str,
    otp_code: str,
) -> str:
    """Compute hex-encoded HMAC-SHA256 digest matching PRD 1B storage format."""
    key_bytes = secret_key.encode() if isinstance(secret_key, str) else secret_key
    message = f"{salt}:{order_id}:{otp_code}".encode()
    return hmac.new(key_bytes, message, hashlib.sha256).hexdigest()


def verify_otp_hmac(
    *,
    secret_key: str | bytes,
    stored_otp_hash: str,
    order_id: UUID | str,
    submitted_otp: str,
) -> bool:
    """
    Verify a submitted 6-digit OTP against a stored `salt$hmac_sha256` hash
    in constant time using `hmac.compare_digest`.
    """
    if not stored_otp_hash or "$" not in stored_otp_hash:
        return False

    salt, expected_digest = stored_otp_hash.split("$", 1)
    if not salt or not expected_digest:
        return False

    normalized_otp = (submitted_otp or "").strip()
    if len(normalized_otp) != 6 or not normalized_otp.isdigit():
        return False

    candidate_digest = compute_otp_digest(
        secret_key,
        salt=salt,
        order_id=order_id,
        otp_code=normalized_otp,
    )
    return hmac.compare_digest(candidate_digest, expected_digest)
