"""Persistence ports for payment application use cases."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol
from uuid import UUID


class GatewayAdapterError(Exception):
    """Raised when a payment provider request fails."""


class GatewaySessionResult(Protocol):
    provider_order_id: str
    payment_session_id: str
    upi_uri: str
    payment_url: str


class PaymentGatewayPort(Protocol):
    def create_session(
        self,
        *,
        provider_order_id: str,
        amount_paise: int,
        currency: str,
        customer_id: str,
        customer_phone: str,
    ) -> GatewaySessionResult: ...


class PaymentIntentCreationRepository(Protocol):
    def get_by_idempotency_key(
        self, *, user_id: UUID, idempotency_key: str
    ) -> dict[str, Any] | None: ...

    def get_profile_for_checkout(self, user_id: UUID) -> dict[str, Any] | None: ...

    def get_checkout_data(
        self, *, tenant_id: UUID, canteen_id: UUID, menu_item_ids: list[UUID]
    ) -> dict[str, Any]: ...

    def create_intent(
        self,
        *,
        intent_id: UUID,
        tenant_id: UUID,
        canteen_id: UUID,
        user_id: UUID,
        idempotency_key: str,
        request_hash: str,
        cart_snapshot: dict[str, Any],
        pickup_slot: datetime,
        subtotal_paise: int,
        gst_rate_percent: str,
        gst_amount_paise: int,
        is_tax_inclusive: bool,
        amount_paise: int,
        provider: str,
        provider_order_id: str,
        expires_at: datetime,
    ) -> tuple[dict[str, Any], bool]: ...

    def update_gateway_session(
        self,
        *,
        intent_id: UUID,
        payment_session_id: str,
        upi_uri: str,
        payment_url: str,
    ) -> dict[str, Any]: ...


class PaymentWebhookEventRepository(Protocol):
    """Port for storing provider webhook events idempotently."""

    def record_event(
        self,
        *,
        provider: str,
        provider_event_id: str,
        provider_order_id: str,
        event_type: str,
        raw_payload: dict[str, Any],
    ) -> bool:
        """Return True when the event is newly recorded, False when it already exists."""

