"""Use case for creating an idempotent Zoho payment intent."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
import hmac
import json
from typing import Any
from uuid import UUID, uuid4

from application.payments.ports import (
    GatewayAdapterError,
    PaymentGatewayPort,
    PaymentIntentCreationRepository,
)
from domain.accounts.policies import StrikePolicy
from domain.common.exceptions import (
    ConflictDomainException,
    NotFoundDomainException,
    ValidationDomainException,
)
from domain.orders.policies import MAX_ORDER_ITEMS
from domain.payments.entities import HOLD_TTL_MINUTES, PaymentProvider
from domain.payments.exceptions import PaymentGatewayError
from domain.canteens.scheduling import IST


@dataclass(frozen=True)
class PaymentIntentItemInput:
    menu_item_id: UUID
    quantity: int


@dataclass(frozen=True)
class CreatePaymentIntentCommand:
    tenant_id: UUID
    user_id: UUID
    canteen_id: UUID
    pickup_slot: str
    idempotency_key: str
    items: list[PaymentIntentItemInput]
    now_utc: datetime | None = None


class CreatePaymentIntentUseCase:
    def __init__(
        self,
        repository: PaymentIntentCreationRepository,
        gateway: PaymentGatewayPort,
    ) -> None:
        self._repository = repository
        self._gateway = gateway

    def execute(self, cmd: CreatePaymentIntentCommand) -> dict[str, Any]:
        if not cmd.items:
            raise ValidationDomainException(
                "Checkout must contain at least one item.",
                code="EMPTY_ORDER",
            )
        key = cmd.idempotency_key.strip()
        if not key or len(key) > 128:
            raise ValidationDomainException(
                "A valid Idempotency-Key header is required.",
                code="MISSING_IDEMPOTENCY_KEY",
            )

        quantities: dict[UUID, int] = {}
        for item in cmd.items:
            if item.quantity <= 0:
                raise ValidationDomainException(
                    "Item quantity must be >= 1.",
                    code="INVALID_QUANTITY",
                )
            quantities[item.menu_item_id] = quantities.get(item.menu_item_id, 0) + item.quantity

        total_quantity = sum(quantities.values())
        if total_quantity > MAX_ORDER_ITEMS:
            raise ValidationDomainException(
                f"An order cannot contain more than {MAX_ORDER_ITEMS} items.",
                code="MAX_ITEMS_EXCEEDED",
            )

        now_utc = _as_utc(cmd.now_utc or datetime.now(timezone.utc))
        pickup_slot = _parse_pickup_slot(cmd.pickup_slot, now_utc=now_utc)
        item_quantities = sorted(
            ((str(item_id), quantity) for item_id, quantity in quantities.items()),
            key=lambda entry: entry[0],
        )
        request_hash = _request_hash(
            tenant_id=cmd.tenant_id,
            canteen_id=cmd.canteen_id,
            pickup_slot=pickup_slot,
            items=item_quantities,
        )

        existing = self._repository.get_by_idempotency_key(
            user_id=cmd.user_id,
            idempotency_key=key,
        )
        if existing is not None:
            if existing["provider"] != PaymentProvider.ZOHO_PAY.value:
                raise ConflictDomainException(
                    "Idempotency-Key was already used for a different payment provider.",
                    code="IDEMPOTENCY_KEY_REUSED",
                )
            _verify_request_hash(existing["request_hash"], request_hash)
            if existing["payment_session_id"]:
                return _response(existing, is_replay=True)
            if existing["expires_at"] <= now_utc:
                raise ConflictDomainException(
                    "Payment intent expired before a gateway session was created; use a new Idempotency-Key.",
                    code="PAYMENT_INTENT_EXPIRED",
                )
            intent = existing
        else:
            intent = None

        profile = self._repository.get_profile_for_checkout(cmd.user_id)
        if profile is None:
            raise NotFoundDomainException(
                "Consumer profile not found.",
                code="PROFILE_NOT_FOUND",
            )
        customer_phone = str(profile.get("phone") or "").strip()
        if not customer_phone:
            raise ValidationDomainException(
                "Add a phone number to your profile before starting checkout.",
                code="PHONE_REQUIRED",
            )
        StrikePolicy.ensure_not_suspended(
            strike_count=int(profile.get("strike_count", 0)),
            suspended_until=profile.get("suspended_until"),
            now_utc=now_utc,
        )

        if intent is None:
            checkout = self._repository.get_checkout_data(
                tenant_id=cmd.tenant_id,
                canteen_id=cmd.canteen_id,
                menu_item_ids=list(quantities),
            )
            intent_values = _calculate_intent_values(
                checkout=checkout,
                quantities=quantities,
                tenant_id=cmd.tenant_id,
                canteen_id=cmd.canteen_id,
                pickup_slot=pickup_slot,
            )
            intent, created = self._repository.create_intent(
                intent_id=uuid4(),
                tenant_id=cmd.tenant_id,
                canteen_id=cmd.canteen_id,
                user_id=cmd.user_id,
                idempotency_key=key,
                request_hash=request_hash,
                cart_snapshot=intent_values["cart_snapshot"],
                pickup_slot=pickup_slot,
                subtotal_paise=intent_values["subtotal_paise"],
                gst_rate_percent=intent_values["gst_rate_percent"],
                gst_amount_paise=intent_values["gst_amount_paise"],
                is_tax_inclusive=intent_values["is_tax_inclusive"],
                amount_paise=intent_values["amount_paise"],
                provider=PaymentProvider.ZOHO_PAY.value,
                provider_order_id=f"pi_{uuid4().hex}",
                expires_at=now_utc + timedelta(minutes=HOLD_TTL_MINUTES),
            )
            _verify_request_hash(intent["request_hash"], request_hash)
            if not created and intent["payment_session_id"]:
                return _response(intent, is_replay=True)

        try:
            session = self._gateway.create_session(
                provider_order_id=intent["provider_order_id"],
                amount_paise=int(intent["amount_paise"]),
                currency=intent["currency"],
                customer_id=str(cmd.user_id),
                customer_phone=customer_phone,
            )
        except GatewayAdapterError as exc:
            raise PaymentGatewayError() from exc

        if not session.payment_session_id.strip():
            raise PaymentGatewayError("Payment gateway returned an empty session identifier.")
        if session.provider_order_id and session.provider_order_id != intent["provider_order_id"]:
            raise PaymentGatewayError("Payment gateway returned a mismatched order reference.")

        updated = self._repository.update_gateway_session(
            intent_id=intent["id"],
            payment_session_id=session.payment_session_id,
            upi_uri=session.upi_uri,
            payment_url=session.payment_url,
        )
        return _response(updated, is_replay=False)


def _calculate_intent_values(
    *,
    checkout: dict[str, Any],
    quantities: dict[UUID, int],
    tenant_id: UUID,
    canteen_id: UUID,
    pickup_slot: datetime,
) -> dict[str, Any]:
    canteen = checkout.get("canteen")
    if canteen is None:
        raise NotFoundDomainException("Canteen not found.", code="CANTEEN_NOT_FOUND")
    if canteen["tenant_id"] != tenant_id:
        raise ValidationDomainException(
            "Canteen does not belong to the resolved tenant.",
            code="CROSS_TENANT_CANTEEN",
        )
    if not canteen["is_active"]:
        raise ValidationDomainException(
            "Canteen is currently inactive.",
            code="CANTEEN_INACTIVE",
        )

    items = {item["id"]: item for item in checkout.get("items", [])}
    if len(items) != len(quantities):
        raise NotFoundDomainException(
            "One or more menu items were not found.",
            code="MENU_ITEM_NOT_FOUND",
        )

    snapshot_items: list[dict[str, Any]] = []
    subtotal_paise = 0
    for item_id in sorted(quantities, key=str):
        item = items[item_id]
        if item["canteen_id"] != canteen_id or item["tenant_id"] != tenant_id:
            raise ValidationDomainException(
                "All checkout items must belong to the target canteen and tenant.",
                code="CROSS_CANTEEN_ITEM",
            )
        if item["is_sold_out"]:
            raise ValidationDomainException(
                f"Menu item '{item['name']}' is sold out.",
                code="ITEM_SOLD_OUT",
            )
        unit_price_paise = _rupees_to_paise(item["price"])
        quantity = quantities[item_id]
        line_amount_paise = unit_price_paise * quantity
        subtotal_paise += line_amount_paise
        snapshot_items.append(
            {
                "menu_item_id": str(item_id),
                "name": item["name"],
                "quantity": quantity,
                "unit_price_paise": unit_price_paise,
                "line_amount_paise": line_amount_paise,
            }
        )

    tax = checkout.get("tax_config")
    if tax is None:
        raise NotFoundDomainException(
            "Canteen tax configuration not found.",
            code="TAX_CONFIG_NOT_FOUND",
        )
    try:
        rate = Decimal(str(tax["gst_rate_percent"]))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValidationDomainException("Invalid GST rate.", code="INVALID_GST_RATE") from exc
    if rate < 0 or rate > 28:
        raise ValidationDomainException("Invalid GST rate.", code="INVALID_GST_RATE")
    inclusive = tax["is_tax_inclusive"]
    if not isinstance(inclusive, bool):
        raise ValidationDomainException(
            "Canteen tax inclusive configuration must be a boolean.",
            code="INVALID_TAX_CONFIG",
        )
    if inclusive:
        tax_denominator = Decimal(100) + rate
        gst_amount_paise = int(
            (Decimal(subtotal_paise) * rate / tax_denominator).quantize(
                Decimal("1"), rounding=ROUND_HALF_UP
            )
        )
        amount_paise = subtotal_paise
    else:
        gst_amount_paise = int(
            (Decimal(subtotal_paise) * rate / Decimal(100)).quantize(
                Decimal("1"), rounding=ROUND_HALF_UP
            )
        )
        amount_paise = subtotal_paise + gst_amount_paise
    if amount_paise <= 0:
        raise ValidationDomainException("Payment amount must be positive.", code="INVALID_AMOUNT")

    return {
        "subtotal_paise": subtotal_paise,
        "gst_rate_percent": f"{rate:.2f}",
        "gst_amount_paise": gst_amount_paise,
        "is_tax_inclusive": inclusive,
        "amount_paise": amount_paise,
        "cart_snapshot": {
            "items": snapshot_items,
            "pickup_slot": pickup_slot.isoformat(),
            "subtotal_paise": subtotal_paise,
            "gst_rate_percent": f"{rate:.2f}",
            "gst_amount_paise": gst_amount_paise,
            "is_tax_inclusive": inclusive,
        },
    }


def _rupees_to_paise(value: Any) -> int:
    try:
        rupees = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValidationDomainException("Invalid menu item price.", code="INVALID_AMOUNT") from exc
    if not rupees.is_finite() or rupees < 0:
        raise ValidationDomainException("Invalid menu item price.", code="INVALID_AMOUNT")
    paise = rupees * 100
    if paise != paise.to_integral_value():
        raise ValidationDomainException(
            "Menu item price must have at most two decimal places.",
            code="INVALID_AMOUNT",
        )
    return int(paise)


def _parse_pickup_slot(raw_slot: str, *, now_utc: datetime) -> datetime:
    cleaned = raw_slot.strip()
    parsed: datetime | None = None
    if cleaned:
        try:
            parsed = datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
        except ValueError:
            try:
                parsed_time = time.fromisoformat(cleaned)
                parsed = datetime.combine(
                    now_utc.astimezone(IST).date(),
                    parsed_time,
                    tzinfo=IST,
                )
            except ValueError:
                parsed = None
    if parsed is None:
        raise ValidationDomainException(
            "pickup_slot must be an ISO timestamp or local time.",
            code="INVALID_PICKUP_SLOT",
        )
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=IST)
    parsed_utc = parsed.astimezone(timezone.utc)
    if parsed_utc <= now_utc:
        raise ValidationDomainException(
            "pickup_slot must be in the future.",
            code="INVALID_PICKUP_SLOT",
        )
    return parsed_utc


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("now_utc must be timezone-aware.")
    return value.astimezone(timezone.utc)


def _request_hash(
    *,
    tenant_id: UUID,
    canteen_id: UUID,
    pickup_slot: datetime,
    items: list[tuple[str, int]],
) -> str:
    canonical = json.dumps(
        {
            "tenant_id": str(tenant_id),
            "canteen_id": str(canteen_id),
            "pickup_slot": pickup_slot.isoformat(),
            "items": items,
        },
        separators=(",", ":"),
        sort_keys=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _verify_request_hash(existing_hash: str, incoming_hash: str) -> None:
    if not hmac.compare_digest(existing_hash, incoming_hash):
        raise ConflictDomainException(
            "Idempotency-Key was already used with a different request payload.",
            code="IDEMPOTENCY_KEY_REUSED",
        )


def _response(intent: dict[str, Any], *, is_replay: bool) -> dict[str, Any]:
    snapshot = intent["cart_snapshot"]
    return {
        "intent_id": str(intent["id"]),
        "provider": intent["provider"],
        "currency": intent["currency"],
        "subtotal_paise": intent["subtotal_paise"],
        "gst_rate_percent": f"{Decimal(str(intent['gst_rate_percent'])):.2f}",
        "gst_amount_paise": intent["gst_amount_paise"],
        "is_tax_inclusive": intent["is_tax_inclusive"],
        "amount_paise": intent["amount_paise"],
        "status": intent["status"],
        "upi_uri": intent["upi_uri"],
        "payment_url": intent["payment_url"],
        "expires_at": intent["expires_at"].isoformat(),
        "cart_snapshot": snapshot,
        "is_replay": is_replay,
    }
