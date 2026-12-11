"""Pure-Python webhook HMAC-SHA256 signature verifier for Zoho Payments."""

import hashlib
import hmac
import time

_HEX_CHARS = frozenset("0123456789abcdefABCDEF")
DEFAULT_MAX_AGE_MS = 300_000
DEFAULT_MAX_FUTURE_SKEW_MS = 300_000


def verify_zoho_signature(
    raw_body: bytes,
    header_sig: str,
    secret: str,
    *,
    max_age_ms: int = DEFAULT_MAX_AGE_MS,
    max_future_skew_ms: int = DEFAULT_MAX_FUTURE_SKEW_MS,
    now_ms: int | None = None,
) -> bool:
    """
    Verify Zoho Payments webhook HMAC-SHA256 signature and millisecond timestamp freshness.

    Header format:
        t=<unix_ms>,v=<hex_sig>
    Algorithm:
        Validate integer Unix millisecond timestamp is within
        [-max_age_ms, +max_future_skew_ms] relative to now_ms.
        signed_payload = f"{timestamp}.".encode("utf-8") + raw_body
        expected = Hex(HMAC-SHA256(secret.encode("utf-8"), signed_payload))
        compare_digest(expected, received_sig.lower())
    """
    if (
        not isinstance(raw_body, bytes)
        or not raw_body
        or not isinstance(header_sig, str)
        or not header_sig.strip()
        or not isinstance(secret, str)
        or not secret
        or max_age_ms < 0
        or max_future_skew_ms < 0
    ):
        return False

    parsed: dict[str, str] = {}
    for part in header_sig.split(","):
        cleaned = part.strip()
        if not cleaned or "=" not in cleaned:
            return False
        key, _, value = cleaned.partition("=")
        key = key.strip()
        value = value.strip()
        if key not in ("t", "v") or key in parsed:
            return False
        parsed[key] = value

    timestamp = parsed.get("t", "")
    received_sig = parsed.get("v", "")
    if not timestamp or not received_sig:
        return False
    if not (timestamp.isascii() and timestamp.isdigit()):
        return False
    if len(received_sig) != 64 or not all(ch in _HEX_CHARS for ch in received_sig):
        return False

    ts_ms = int(timestamp)
    if ts_ms <= 0:
        return False

    current_ms = (time.time_ns() // 1_000_000) if now_ms is None else now_ms
    if current_ms - ts_ms > max_age_ms:
        return False
    if ts_ms - current_ms > max_future_skew_ms:
        return False

    signed_payload = f"{timestamp}.".encode("utf-8") + raw_body
    expected = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, received_sig.lower())
