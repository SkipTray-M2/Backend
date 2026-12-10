"""Django persistence adapter for payment-intent creation."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from django.db import transaction

from domain.common.exceptions import NotFoundDomainException
from infrastructure.persistence.models import (
    PublicCanteen,
    PublicCanteenTaxConfig,
    PublicMenuItem,
    PublicProfile,
)
from infrastructure.persistence.payment_models import PaymentIntentModel


class DjangoPaymentIntentCreationRepository:
    def get_by_idempotency_key(
        self,
        *,
        user_id: UUID,
        idempotency_key: str,
    ) -> dict[str, Any] | None:
        row = PaymentIntentModel.objects.filter(
            user_id=user_id,
            idempotency_key=idempotency_key,
        ).first()
        return _intent_to_dict(row) if row is not None else None

    def get_profile_for_checkout(self, user_id: UUID) -> dict[str, Any] | None:
        profile = PublicProfile.objects.filter(id=user_id).first()
        if profile is None:
            return None
        return {
            "id": profile.id,
            "phone": profile.phone,
            "strike_count": profile.strike_count,
            "suspended_until": profile.suspended_until,
        }

    def get_checkout_data(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        menu_item_ids: list[UUID],
    ) -> dict[str, Any]:
        canteen = PublicCanteen.objects.filter(
            id=canteen_id,
            tenant_id=tenant_id,
        ).first()
        tax_config = PublicCanteenTaxConfig.objects.filter(
            canteen_id=canteen_id,
            tenant_id=tenant_id,
        ).first()
        items = list(
            PublicMenuItem.objects.filter(
                id__in=menu_item_ids,
                tenant_id=tenant_id,
                canteen_id=canteen_id,
            ).values(
                "id",
                "tenant_id",
                "canteen_id",
                "name",
                "price",
                "is_sold_out",
            )
        )
        return {
            "canteen": (
                {
                    "id": canteen.id,
                    "tenant_id": canteen.tenant_id,
                    "is_active": canteen.is_active,
                }
                if canteen is not None
                else None
            ),
            "items": items,
            "tax_config": (
                {
                    "gst_rate_percent": tax_config.gst_rate_percent,
                    "is_tax_inclusive": tax_config.is_tax_inclusive,
                }
                if tax_config is not None
                else None
            ),
        }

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
    ) -> tuple[dict[str, Any], bool]:
        with transaction.atomic():
            row, created = PaymentIntentModel.objects.get_or_create(
                user_id=user_id,
                idempotency_key=idempotency_key,
                defaults={
                    "id": intent_id,
                    "tenant_id": tenant_id,
                    "canteen_id": canteen_id,
                    "request_hash": request_hash,
                    "cart_snapshot": cart_snapshot,
                    "pickup_slot": pickup_slot,
                    "subtotal_paise": subtotal_paise,
                    "gst_rate_percent": gst_rate_percent,
                    "gst_amount_paise": gst_amount_paise,
                    "is_tax_inclusive": is_tax_inclusive,
                    "amount_paise": amount_paise,
                    "currency": "INR",
                    "provider": provider,
                    "provider_order_id": provider_order_id,
                    "payment_session_id": "",
                    "upi_uri": "",
                    "payment_url": "",
                    "status": "INITIATED",
                    "expires_at": expires_at,
                },
            )
        return _intent_to_dict(row), created

    def update_gateway_session(
        self,
        *,
        intent_id: UUID,
        payment_session_id: str,
        upi_uri: str,
        payment_url: str,
    ) -> dict[str, Any]:
        updated = PaymentIntentModel.objects.filter(id=intent_id).update(
            payment_session_id=payment_session_id,
            upi_uri=upi_uri,
            payment_url=payment_url,
        )
        if not updated:
            raise NotFoundDomainException(
                "Payment intent not found.",
                code="PAYMENT_INTENT_NOT_FOUND",
            )
        row = PaymentIntentModel.objects.get(id=intent_id)
        return _intent_to_dict(row)


def _intent_to_dict(row: PaymentIntentModel) -> dict[str, Any]:
    return {
        "id": row.id,
        "tenant_id": row.tenant_id,
        "canteen_id": row.canteen_id,
        "user_id": row.user_id,
        "idempotency_key": row.idempotency_key,
        "request_hash": row.request_hash,
        "cart_snapshot": row.cart_snapshot,
        "pickup_slot": row.pickup_slot,
        "subtotal_paise": row.subtotal_paise,
        "gst_rate_percent": row.gst_rate_percent,
        "gst_amount_paise": row.gst_amount_paise,
        "is_tax_inclusive": row.is_tax_inclusive,
        "amount_paise": row.amount_paise,
        "currency": row.currency,
        "provider": row.provider,
        "provider_order_id": row.provider_order_id,
        "payment_session_id": row.payment_session_id,
        "upi_uri": row.upi_uri,
        "payment_url": row.payment_url,
        "status": row.status,
        "expires_at": row.expires_at,
    }
