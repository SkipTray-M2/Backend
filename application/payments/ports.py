"""Persistence ports for payment application use cases."""

from __future__ import annotations

from typing import Any, Protocol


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

