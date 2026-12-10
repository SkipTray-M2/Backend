"""Use case for verifying and idempotently recording Zoho payment webhooks."""

from __future__ import annotations

import json
from json import JSONDecodeError
from typing import Any

from application.payments.ports import PaymentWebhookEventRepository
from domain.common.exceptions import UnauthorizedDomainException, ValidationDomainException
from domain.payments.entities import PaymentProvider
from domain.payments.webhook_security import verify_zoho_signature


class VerifyZohoWebhookUseCase:
    """Verify a Zoho webhook signature, then persist its event once."""

    def __init__(self, repository: PaymentWebhookEventRepository) -> None:
        self._repository = repository

    def execute(
        self,
        *,
        raw_body: bytes,
        signature: str,
        secret: str,
    ) -> bool:
        """Return True for a new event and False when its provider event ID is a replay."""
        if not verify_zoho_signature(raw_body, signature, secret):
            raise UnauthorizedDomainException("Invalid or stale Zoho webhook signature.")

        try:
            payload: Any = json.loads(raw_body)
        except (JSONDecodeError, UnicodeDecodeError) as exc:
            raise ValidationDomainException(
                "Zoho webhook body must contain valid JSON.",
                code="INVALID_WEBHOOK_PAYLOAD",
            ) from exc

        if not isinstance(payload, dict):
            raise ValidationDomainException(
                "Zoho webhook body must be a JSON object.",
                code="INVALID_WEBHOOK_PAYLOAD",
            )

        provider_event_id = payload.get("provider_event_id")
        event_type = payload.get("event_type")
        provider_order_id = payload.get("provider_order_id", "")
        if (
            not isinstance(provider_event_id, str)
            or not provider_event_id.strip()
            or len(provider_event_id) > 255
            or not isinstance(event_type, str)
            or not event_type.strip()
            or len(event_type) > 128
            or not isinstance(provider_order_id, str)
            or len(provider_order_id) > 128
        ):
            raise ValidationDomainException(
                "Zoho webhook payload must include valid provider_event_id and event_type fields.",
                code="INVALID_WEBHOOK_PAYLOAD",
            )

        return self._repository.record_event(
            provider=PaymentProvider.ZOHO_PAY.value,
            provider_event_id=provider_event_id.strip(),
            provider_order_id=provider_order_id.strip(),
            event_type=event_type.strip(),
            raw_payload=payload,
        )
