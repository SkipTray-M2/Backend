"""Django persistence adapter for payment webhook events."""

from __future__ import annotations

from typing import Any

from application.payments.ports import PaymentWebhookEventRepository
from infrastructure.persistence.payment_models import PaymentWebhookEventModel


class DjangoPaymentWebhookEventRepository(PaymentWebhookEventRepository):
    """Persist provider events using the database's provider/event uniqueness constraint."""

    def record_event(
        self,
        *,
        provider: str,
        provider_event_id: str,
        provider_order_id: str,
        event_type: str,
        raw_payload: dict[str, Any],
    ) -> bool:
        _, created = PaymentWebhookEventModel.objects.get_or_create(
            provider=provider,
            provider_event_id=provider_event_id,
            defaults={
                "provider_order_id": provider_order_id,
                "event_type": event_type,
                "raw_payload": raw_payload,
                "signature_valid": True,
            },
        )
        return created
