"""Pure domain policies and token helpers for canteen pickups."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import secrets
from typing import Iterable
from uuid import UUID

from domain.common.exceptions import ForbiddenDomainException, ValidationDomainException


@dataclass(frozen=True)
class PickupActor:
    id: UUID
    role: str
    is_authenticated: bool
    is_active: bool
    tenant_id: UUID | None
    canteen_id: UUID | None = None
    suspended_until: datetime | None = None


def assert_active_actor(
    actor: PickupActor | None,
    *,
    request_tenant_id: UUID | None = None,
    now: datetime | None = None,
) -> None:
    if not actor or not actor.is_authenticated or not actor.is_active:
        raise ForbiddenDomainException("Authentication required.")

    current_time = now or datetime.now(timezone.utc)
    if actor.suspended_until is not None and actor.suspended_until > current_time:
        raise ForbiddenDomainException("Your account is currently suspended.")

    if actor.tenant_id is None:
        raise ForbiddenDomainException("User is not associated with a tenant.")

    if request_tenant_id is not None and str(actor.tenant_id) != str(request_tenant_id):
        raise ForbiddenDomainException("Cross-tenant access is denied.")


def can_operate_canteen(
    actor: PickupActor | None,
    canteen_id: UUID | str,
    *,
    tenant_id: UUID | str | None = None,
) -> bool:
    if not actor or not actor.is_authenticated or not actor.is_active:
        return False

    effective_tenant_id = tenant_id or actor.tenant_id
    if not effective_tenant_id or str(actor.tenant_id) != str(effective_tenant_id):
        return False

    if actor.role == "UNI_ADMIN":
        return True

    if actor.role in ("CANTEEN_ADMIN", "STAFF"):
        return actor.canteen_id is not None and str(actor.canteen_id) == str(canteen_id)

    return False


def generate_unique_otp(active_otps: Iterable[str]) -> str:
    """Generate a random 6-digit OTP not present in active_otps."""
    existing = set(active_otps)
    for _ in range(50):
        candidate = f"{secrets.randbelow(1_000_000):06d}"
        if candidate not in existing:
            return candidate
    raise ValidationDomainException("Unable to allocate a unique OTP for this canteen right now.")


def generate_signed_qr_payload(
    *,
    secret_key: str,
    tenant_id: UUID,
    canteen_id: UUID,
    order_id: UUID,
    otp_code: str,
) -> str:
    """Build an HMAC-signed QR payload <= 128 chars."""
    nonce = secrets.token_hex(8)
    raw = f"{tenant_id}:{canteen_id}:{order_id}:{otp_code}:{nonce}".encode("utf-8")
    signature = hmac.new(secret_key.encode("utf-8"), raw, hashlib.sha256).hexdigest()[:32]
    return f"stp1:{order_id.hex}:{nonce}:{signature}"
