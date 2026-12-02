"""Repository port definitions for pickup token workflows."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID


@dataclass(frozen=True)
class OrderSnapshot:
    id: UUID
    tenant_id: UUID
    canteen_id: UUID
    user_id: UUID
    order_number: str
    status: str


@dataclass(frozen=True)
class PickupTokenSnapshot:
    id: UUID
    tenant_id: UUID
    canteen_id: UUID
    order_id: UUID
    otp_code: str
    qr_payload: str
    status: str
    expires_at: datetime
    raw_model: Any


class PickupRepository(Protocol):
    def get_order_for_update(self, *, order_id: UUID, tenant_id: UUID) -> OrderSnapshot | None: ...

    def get_order(self, *, order_id: UUID, tenant_id: UUID) -> OrderSnapshot | None: ...

    def canteen_exists(self, *, canteen_id: UUID, tenant_id: UUID) -> bool: ...

    def get_active_otps(self, *, canteen_id: UUID) -> list[str]: ...

    def get_token_by_order(
        self,
        *,
        order_id: UUID,
        tenant_id: UUID,
        for_update: bool = False,
    ) -> PickupTokenSnapshot | None: ...

    def get_token_for_verification(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        otp_code: str = "",
        qr_payload: str = "",
    ) -> PickupTokenSnapshot | None: ...

    def upsert_issued_token(
        self,
        *,
        existing_token_id: UUID | None,
        tenant_id: UUID,
        canteen_id: UUID,
        order_id: UUID,
        otp_code: str,
        qr_payload: str,
        expires_at: datetime,
    ) -> PickupTokenSnapshot: ...

    def mark_token_expired(self, *, token_id: UUID) -> PickupTokenSnapshot: ...

    def mark_token_verified(
        self,
        *,
        token_id: UUID,
        verified_at: datetime,
        verified_by_id: UUID,
    ) -> PickupTokenSnapshot: ...

    def mark_order_completed(self, *, order_id: UUID) -> None: ...

    def log_audit(
        self,
        *,
        tenant_id: UUID,
        pickup_token_id: UUID,
        actor_id: UUID | None,
        action: str,
        notes: str,
    ) -> None: ...

    def list_active_queue(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        now: datetime,
    ) -> list[Any]: ...
