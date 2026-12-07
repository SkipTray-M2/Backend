"""Pure-Python webhook HMAC-SHA256 signature verifiers for Cashfree and Zoho."""

import base64
import hashlib
import hmac

_HEX_CHARS = frozenset("0123456789abcdefABCDEF")


def verify_cashfree_signature(
    raw_body: bytes,
    timestamp: str,
    signature: str,
    secret: str,
) -> bool:
    """
    Verify Cashfree webhook HMAC-SHA256 signature.

    Algorithm:
        signed_payload = timestamp.encode("utf-8") + raw_body
        expected = Base64(HMAC-SHA256(secret.encode("utf-8"), signed_payload))
        compare_digest(expected, signature.strip())
    """
    if (
        not isinstance(raw_body, bytes)
        or not raw_body
        or not isinstance(timestamp, str)
        or not timestamp
        or not isinstance(signature, str)
        or not signature.strip()
        or not isinstance(secret, str)
        or not secret
    ):
        return False

    signed_payload = timestamp.encode("utf-8") + raw_body
    digest = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).digest()
    expected = base64.b64encode(digest).decode("ascii")
    return hmac.compare_digest(expected, signature.strip())


def verify_zoho_signature(raw_body: bytes, header_sig: str, secret: str) -> bool:
    """
    Verify Zoho Payments webhook HMAC-SHA256 signature.

    Header format:
        t=<timestamp>,v=<hex_sig>
    Algorithm:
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
    if len(received_sig) != 64 or not all(ch in _HEX_CHARS for ch in received_sig):
        return False

    signed_payload = f"{timestamp}.".encode("utf-8") + raw_body
    expected = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, received_sig.lower())
