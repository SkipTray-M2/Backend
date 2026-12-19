"""Payment intent creation and status reconciliation use cases (PRD 6B - BE 1)."""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Protocol, runtime_checkable
from uuid import UUID, uuid4

from application.canteens.consumer_use_cases import (
    config_entity_from_row,
    enforce_canteen_max_order_items,
    verify_canteen_in_tenant,
)
from application.common.uow import UnitOfWork
from application.payments.ports import (
    GatewayAdapterError,
    GatewaySessionResult,
    GatewayStatusResult,
    PaymentGatewayPort,
)

logger = logging.getLogger(__name__)
from domain.accounts.policies import StrikePolicy
from domain.canteens.entities import apply_stock_movement
from domain.canteens.scheduling import IST, calculate_order_schedule
from domain.common.exceptions import (
    ConflictDomainException,
    DomainException,
    ForbiddenDomainException,
    ItemSoldOutException,
    NotFoundDomainException,
    ValidationDomainException,
)
from domain.payments.entities import (
    PaymentStatus,
    calculate_gst_breakdown,
    rupees_to_paise_exact,
    validate_payment_status_transition,
)
from domain.payments.webhook_security import verify_zoho_signature

HOLD_TTL_MINUTES = 5
VALID_PROVIDERS: frozenset[str] = frozenset({"ZOHO_PAY"})

INTENT_STATUS_CREATED = PaymentStatus.CREATED.value
INTENT_STATUS_PENDING = PaymentStatus.PENDING.value
INTENT_STATUS_PAID = PaymentStatus.PAID.value
INTENT_STATUS_FAILED = PaymentStatus.FAILED.value
INTENT_STATUS_EXPIRED = PaymentStatus.EXPIRED.value
INTENT_STATUS_REFUND_REQUIRED = PaymentStatus.REFUND_REQUIRED.value
INTENT_STATUS_REFUNDED = PaymentStatus.REFUNDED.value

TERMINAL_GATEWAY_FAILURE_STATUSES: frozenset[str] = frozenset(
    {"FAILED", "CANCELLED", "CANCELED", "TERMINATED", "USER_DROPPED", "VOID", "PAYMENT_FAILED"}
)
TERMINAL_GATEWAY_EXPIRED_STATUSES: frozenset[str] = frozenset({"EXPIRED", "PAYMENT_EXPIRED"})
PAID_EVENT_STATUSES: frozenset[str] = frozenset(
    {"PAID", "SUCCEEDED", "CAPTURED", "COMPLETED", "PAYMENT_SUCCEEDED"}
)
REFUND_PENDING_EVENT_STATUSES: frozenset[str] = frozenset(
    {
        "REFUND_INITIATED",
        "REFUND_PENDING",
        "REFUND_PROCESSING",
        "REFUND_REQUESTED",
        "REFUND_ACCEPTED",
    }
)
REFUND_CONFIRMED_EVENT_STATUSES: frozenset[str] = frozenset(
    {"REFUNDED", "REFUND_SUCCEEDED", "REFUND_COMPLETED"}
)


class IdempotencyMismatchError(ConflictDomainException):
    """Raised when an Idempotency-Key is reused with a different request payload."""

    def __init__(
        self,
        message: str = "Idempotency-Key was already used with a different request payload.",
    ) -> None:
        super().__init__(message, code="IDEMPOTENCY_KEY_REUSED")


class HoldExpiredError(ConflictDomainException):
    """Raised when a payment intent hold window has expired."""

    def __init__(self, message: str = "Payment intent hold window has expired.") -> None:
        super().__init__(message, code="HOLD_EXPIRED")


class InsufficientPaymentStockError(ConflictDomainException):
    """Raised when available stock is insufficient to reserve a checkout hold."""

    def __init__(
        self,
        message: str = "Insufficient stock to reserve requested items.",
    ) -> None:
        super().__init__(message, code="INSUFFICIENT_STOCK")


class PaymentGatewayError(DomainException):
    """Raised when an upstream payment gateway fails or times out."""

    def __init__(
        self,
        message: str = "Payment gateway request failed.",
        *,
        extra: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            message,
            code="PAYMENT_GATEWAY_ERROR",
            http_status=502,
            extra=extra,
        )


class WebhookSignatureError(DomainException):
    """Raised when webhook HMAC verification fails or secret is missing."""

    def __init__(
        self,
        message: str = "Invalid payment webhook signature.",
    ) -> None:
        super().__init__(
            message,
            code="INVALID_WEBHOOK_SIGNATURE",
            http_status=401,
        )


@dataclass(frozen=True)
class PaymentIntentItemInput:
    """Single item requested for payment intent creation."""

    menu_item_id: UUID
    quantity: int


@dataclass(frozen=True)
class CreatePaymentIntentCommand:
    """Input command for CreatePaymentIntentUseCase."""

    tenant_id: UUID
    user_id: UUID
    canteen_id: UUID
    pickup_slot: str
    idempotency_key: str
    items: list[PaymentIntentItemInput]
    provider: str = "ZOHO_PAY"
    customer_phone: str = "9999999999"
    is_takeaway: bool = False
    now_utc: datetime | None = None


@runtime_checkable
class PaymentIntentRepository(Protocol):
    """Persistence contract for atomic payment intent holds and status updates."""

    def get_by_idempotency_key(
        self,
        *,
        user_id: UUID,
        idempotency_key: str,
        for_update: bool = False,
    ) -> dict[str, Any] | None: ...

    def get_by_id(
        self,
        intent_id: UUID,
        *,
        for_update: bool = False,
    ) -> dict[str, Any] | None: ...

    def get_by_provider_order_id(
        self,
        provider_order_id: str,
        *,
        for_update: bool = False,
    ) -> dict[str, Any] | None: ...

    def get_profile_for_checkout(
        self,
        user_id: UUID,
        *,
        for_update: bool = False,
    ) -> dict[str, Any] | None: ...

    def get_canteen_for_checkout(
        self,
        *,
        canteen_id: UUID,
        tenant_id: UUID | None = None,
    ) -> dict[str, Any] | None: ...

    def get_lunch_slot_config(
        self,
        canteen_id: UUID,
        *,
        for_update: bool = False,
    ) -> dict[str, Any] | None: ...

    def get_tax_config(self, canteen_id: UUID) -> dict[str, Any] | None: ...

    def lock_menu_items(self, item_ids: list[UUID]) -> list[dict[str, Any]]: ...

    def lock_inventory_products(self, product_ids: list[UUID]) -> list[dict[str, Any]]: ...

    def get_slot_occupancy(
        self,
        *,
        canteen_id: UUID,
        target_date: date,
        now_utc: datetime,
    ) -> tuple[dict[str, int], int]: ...

    def reserve_inventory_stock(
        self,
        *,
        product_id: UUID,
        expected_min_stock: int,
        new_stock: int,
    ) -> bool: ...

    def sync_menu_sold_out_for_product(
        self,
        *,
        product_id: UUID,
        is_sold_out: bool,
    ) -> None: ...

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
        gst_rate_percent: Decimal | str,
        gst_amount_paise: int,
        amount_paise: int,
        is_tax_inclusive: bool,
        currency: str,
        provider: str,
        provider_order_id: str,
        payment_session_id: str,
        upi_uri: str,
        payment_url: str,
        expires_at: datetime,
        created_at: datetime,
        status: str = INTENT_STATUS_CREATED,
    ) -> dict[str, Any]: ...

    def mark_session_pending(
        self,
        *,
        intent_id: UUID,
        provider_order_id: str,
        payment_session_id: str,
        upi_uri: str,
        payment_url: str,
    ) -> dict[str, Any]: ...

    def get_active_intents_for_user_canteen(
        self,
        user_id: UUID,
        canteen_id: UUID,
        now_utc: datetime,
        *,
        for_update: bool = False,
    ) -> list[dict[str, Any]]: ...

    def expire_intent_and_release_stock(
        self,
        *,
        intent_id: UUID,
        now_utc: datetime,
        target_status: str = INTENT_STATUS_EXPIRED,
    ) -> dict[str, Any] | None: ...

    def update_intent_reconciliation(
        self,
        *,
        intent_id: UUID,
        status: str,
        order_id: UUID | None = None,
        transaction_reference_number: str | None = None,
    ) -> dict[str, Any] | None: ...

    def record_webhook_event_if_new(
        self,
        *,
        provider: str,
        provider_event_id: str,
        provider_order_id: str,
        event_type: str,
        raw_payload: dict[str, Any],
        signature_valid: bool,
        processed_at: datetime | None = None,
    ) -> bool: ...

    def mark_webhook_event_processed(
        self,
        *,
        provider: str,
        provider_event_id: str,
        processed_at: datetime,
    ) -> None: ...


@runtime_checkable
class PaymentWebhookEventRepository(Protocol):
    """Persistence contract for atomic webhook event deduplication and completion."""

    def record_webhook_event_if_new(
        self,
        *,
        provider: str,
        provider_event_id: str,
        provider_order_id: str,
        event_type: str,
        raw_payload: dict[str, Any],
        signature_valid: bool,
        processed_at: datetime | None = None,
    ) -> bool: ...

    def mark_webhook_event_processed(
        self,
        *,
        provider: str,
        provider_event_id: str,
        processed_at: datetime,
    ) -> None: ...


@runtime_checkable
class PaymentIntentOrderPromotionRepository(Protocol):
    """Persistence port for converting a paid intent into its order."""

    def create_order_for_payment_intent(
        self,
        *,
        intent_id: UUID,
        tenant_id: UUID,
        canteen_id: UUID,
        user_id: UUID,
        pickup_slot: datetime,
        pickup_time: str,
        subtotal_amount: Decimal,
        total_tax_amount: Decimal,
        total_amount: Decimal,
        items: list[dict[str, Any]],
        is_takeaway: bool = False,
    ) -> dict[str, Any]: ...


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def compute_request_hash(
    *,
    canteen_id: UUID,
    pickup_slot: str,
    sorted_items: list[tuple[UUID, int]],
    is_takeaway: bool = False,
) -> str:
    """Compute canonical SHA-256 hash of (canteen_id, pickup_slot, sorted_items, is_takeaway)."""
    canonical_payload = {
        "canteen_id": str(canteen_id),
        "pickup_slot": pickup_slot,
        "is_takeaway": bool(is_takeaway),
        "items": [
            {"menu_item_id": str(menu_item_id), "quantity": int(quantity)}
            for menu_item_id, quantity in sorted_items
        ],
    }
    encoded = json.dumps(
        canonical_payload,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def verify_request_hash(existing_hash: str, incoming_hash: str) -> None:
    """Raise IdempotencyMismatchError when an idempotency key is reused with a new payload."""
    if existing_hash != incoming_hash:
        raise IdempotencyMismatchError()


def validate_idempotency_key(raw_key: str | None) -> str:
    """Validate that Idempotency-Key is present and a canonical UUIDv4 string."""
    cleaned = (raw_key or "").strip()
    if not cleaned:
        raise ValidationDomainException(
            "Idempotency-Key header is required.",
            code="MISSING_IDEMPOTENCY_KEY",
        )
    try:
        parsed = UUID(cleaned)
    except ValueError as exc:
        raise ValidationDomainException(
            "Idempotency-Key must be a valid UUIDv4.",
            code="INVALID_IDEMPOTENCY_KEY",
        ) from exc
    if parsed.version != 4:
        raise ValidationDomainException(
            "Idempotency-Key must be a valid UUIDv4.",
            code="INVALID_IDEMPOTENCY_KEY",
        )
    return str(parsed)


def _parse_pickup_slot(
    raw_slot: str,
    *,
    now_ist: datetime,
    config_custom_slots: tuple[str, ...],
) -> tuple[str, date, str]:
    """Parse ISO TIMESTAMPTZ or slot label into (canonical_slot_for_hash, target_date, slot_label)."""
    cleaned = (raw_slot or "").strip()
    if not cleaned:
        raise ValidationDomainException("pickup_slot is required.", code="INVALID_PICKUP_SLOT")

    if "T" in cleaned or " " in cleaned:
        iso_candidate = cleaned.replace("Z", "+00:00")
        try:
            parsed_dt = datetime.fromisoformat(iso_candidate)
        except ValueError as exc:
            raise ValidationDomainException(
                "pickup_slot must be an ISO 8601 timestamp or valid slot label.",
                code="INVALID_PICKUP_SLOT",
            ) from exc
        if parsed_dt.tzinfo is None:
            parsed_dt = parsed_dt.replace(tzinfo=IST)
        slot_ist = parsed_dt.astimezone(IST)
        canonical = parsed_dt.astimezone(UTC).isoformat()
        hhmm = slot_ist.strftime("%H:%M")
        matched_custom = next(
            (s for s in config_custom_slots if s == hhmm or s.startswith(f"{hhmm}-")),
            None,
        )
        return canonical, slot_ist.date(), matched_custom or hhmm

    return cleaned, now_ist.date(), cleaned


def _resolve_gateway(
    gateway: PaymentGatewayPort | dict[str, PaymentGatewayPort],
    provider: str,
) -> PaymentGatewayPort:
    if isinstance(gateway, dict):
        selected = gateway.get(provider)
        if selected is None:
            raise ValidationDomainException(
                f"Unsupported payment provider '{provider}'.",
                code="UNSUPPORTED_PAYMENT_PROVIDER",
            )
        return selected
    return gateway


def _session_response(
    intent: dict[str, Any],
    *,
    is_replay: bool,
) -> dict[str, Any]:
    expires_at = intent["expires_at"]
    expires_str = (
        _ensure_utc(expires_at).isoformat()
        if hasattr(expires_at, "isoformat")
        else str(expires_at)
    )
    return {
        "intent_id": str(intent["id"]),
        "provider": intent["provider"],
        "currency": intent["currency"],
        "subtotal_paise": int(intent["subtotal_paise"]),
        "gst_rate_percent": str(intent["gst_rate_percent"]),
        "gst_amount_paise": int(intent["gst_amount_paise"]),
        "is_tax_inclusive": bool(intent["is_tax_inclusive"]),
        "amount_paise": int(intent["amount_paise"]),
        "upi_uri": intent.get("upi_uri") or "",
        "payment_url": intent.get("payment_url") or "",
        "expires_at": expires_str,
        "status": intent["status"],
        "order_id": str(intent["order_id"]) if intent.get("order_id") else None,
        "is_replay": is_replay,
    }


class _CanteenLookupAdapter:
    """Thin adapter letting shared domain verification helpers read from PaymentIntentRepository."""

    def __init__(self, repo: PaymentIntentRepository) -> None:
        self._repo = repo

    def get_canteen(
        self,
        canteen_id: UUID,
        *,
        tenant_id: UUID | None = None,
    ) -> dict[str, Any] | None:
        return self._repo.get_canteen_for_checkout(
            canteen_id=canteen_id,
            tenant_id=tenant_id,
        )


class CreatePaymentIntentUseCase:
    """Create an idempotent 5-minute stock/slot hold and payment gateway session."""

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        intent_repo: PaymentIntentRepository,
        gateway: PaymentGatewayPort | dict[str, PaymentGatewayPort],
    ) -> None:
        self._uow_factory = uow_factory
        self._intent_repo = intent_repo
        self._gateway = gateway

    def execute(self, cmd: CreatePaymentIntentCommand) -> dict[str, Any]:
        if not cmd.items:
            raise ValidationDomainException(
                "Checkout must contain at least one item.",
                code="EMPTY_ORDER",
            )

        idem_uuid = validate_idempotency_key(cmd.idempotency_key)
        provider = (cmd.provider or "ZOHO_PAY").strip().upper()
        if provider not in VALID_PROVIDERS:
            raise ValidationDomainException(
                "provider must be ZOHO_PAY.",
                code="UNSUPPORTED_PAYMENT_PROVIDER",
            )

        aggregated_qty: dict[UUID, int] = {}
        for entry in cmd.items:
            if (
                isinstance(entry.quantity, bool)
                or not isinstance(entry.quantity, int)
                or entry.quantity <= 0
            ):
                raise ValidationDomainException(
                    "Item quantity must be >= 1.",
                    code="INVALID_QUANTITY",
                )
            aggregated_qty[entry.menu_item_id] = (
                aggregated_qty.get(entry.menu_item_id, 0) + entry.quantity
            )

        sorted_item_ids = sorted(aggregated_qty.keys(), key=lambda x: str(x))
        sorted_items = [(item_id, aggregated_qty[item_id]) for item_id in sorted_item_ids]

        now_utc = _ensure_utc(cmd.now_utc or datetime.now(UTC))
        now_ist = now_utc.astimezone(IST)

        # Normalize ISO timestamps to UTC before hashing while preserving slot labels as-is.
        canonical_slot_for_hash, _, _ = _parse_pickup_slot(
            cmd.pickup_slot,
            now_ist=now_ist,
            config_custom_slots=(),
        )
        request_hash = compute_request_hash(
            canteen_id=cmd.canteen_id,
            pickup_slot=canonical_slot_for_hash,
            sorted_items=sorted_items,
            is_takeaway=cmd.is_takeaway,
        )

        with self._uow_factory():
            profile = self._intent_repo.get_profile_for_checkout(cmd.user_id, for_update=True)
            if profile is None:
                raise NotFoundDomainException(
                    "Consumer profile not found.",
                    code="PROFILE_NOT_FOUND",
                )

            existing = self._intent_repo.get_by_idempotency_key(
                user_id=cmd.user_id,
                idempotency_key=idem_uuid,
                for_update=True,
            )
            if existing is not None:
                verify_request_hash(existing["request_hash"], request_hash)
                return _session_response(existing, is_replay=True)

            StrikePolicy.ensure_not_suspended(
                strike_count=int(profile.get("strike_count", 0)),
                suspended_until=profile.get("suspended_until"),
                now_utc=now_utc,
            )

            canteen = verify_canteen_in_tenant(
                _CanteenLookupAdapter(self._intent_repo),  # type: ignore[arg-type]
                canteen_id=cmd.canteen_id,
                tenant_id=cmd.tenant_id,
            )
            if not canteen["is_active"]:
                raise ValidationDomainException(
                    "Canteen is currently inactive.",
                    code="CANTEEN_INACTIVE",
                )

            config_row = self._intent_repo.get_lunch_slot_config(
                cmd.canteen_id,
                for_update=True,
            )
            config = config_entity_from_row(config_row)
            enforce_canteen_max_order_items(
                (entry.quantity for entry in cmd.items),
                config_row=config_row,
            )

            # Expire any prior unexpired active hold for this (user, canteen) before
            # checking slot capacity or reserving replacement stock, within the same UoW.
            active_intents = self._intent_repo.get_active_intents_for_user_canteen(
                user_id=cmd.user_id,
                canteen_id=cmd.canteen_id,
                now_utc=now_utc,
                for_update=True,
            )
            for active_intent in active_intents:
                self._intent_repo.expire_intent_and_release_stock(
                    intent_id=active_intent["id"],
                    now_utc=now_utc,
                    target_status=INTENT_STATUS_EXPIRED,
                )

            _, target_date, slot_label = _parse_pickup_slot(
                cmd.pickup_slot,
                now_ist=now_ist,
                config_custom_slots=config.custom_slots,
            )

            locked_items = self._intent_repo.lock_menu_items(sorted_item_ids)
            items_by_id = {item["id"]: item for item in locked_items}
            if len(items_by_id) != len(sorted_item_ids):
                raise NotFoundDomainException(
                    "One or more menu items were not found.",
                    code="MENU_ITEM_NOT_FOUND",
                )

            prep_times: list[int] = []
            inv_qty_by_product: dict[UUID, int] = {}
            subtotal_paise = 0
            snapshot_items: list[dict[str, Any]] = []

            for item_id in sorted_item_ids:
                item = items_by_id[item_id]
                if item.get("tenant_id") is not None and item["tenant_id"] != cmd.tenant_id:
                    raise ValidationDomainException(
                        "All checkout items must belong to the target tenant.",
                        code="CROSS_TENANT_ITEM",
                    )
                if item["canteen_id"] != cmd.canteen_id:
                    raise ValidationDomainException(
                        "All checkout items must belong to the target canteen.",
                        code="CROSS_CANTEEN_ITEM",
                    )
                if not item.get("is_available", True) or item.get("is_sold_out", False):
                    raise ItemSoldOutException(item.get("name"))
                prep_times.append(int(item.get("prep_time_minutes", 10)))
                qty = aggregated_qty[item_id]
                inv_pid = item.get("inv_product_id")
                if inv_pid is not None:
                    inv_qty_by_product[inv_pid] = (
                        inv_qty_by_product.get(inv_pid, 0) + qty
                    )

                unit_price_paise = rupees_to_paise_exact(item["price"])
                line_amount_paise = unit_price_paise * qty
                subtotal_paise += line_amount_paise
                snapshot_items.append(
                    {
                        "menu_item_id": str(item_id),
                        "inv_product_id": str(inv_pid) if inv_pid else None,
                        "name": item["name"],
                        "quantity": qty,
                        "unit_price_paise": unit_price_paise,
                        "line_amount_paise": line_amount_paise,
                    }
                )

            tax_config = self._intent_repo.get_tax_config(cmd.canteen_id)
            if tax_config is None:
                raise NotFoundDomainException(
                    "Canteen tax configuration not found.",
                    code="TAX_CONFIG_NOT_FOUND",
                )
            if tax_config.get("tenant_id") is not None and tax_config["tenant_id"] != cmd.tenant_id:
                raise ValidationDomainException(
                    "Canteen tax configuration does not belong to target tenant.",
                    code="CROSS_TENANT_TAX_CONFIG",
                )
            raw_rate = tax_config.get("gst_rate_percent")
            if raw_rate is None:
                raise ValidationDomainException(
                    "Canteen GST rate configuration is missing.",
                    code="INVALID_GST_RATE",
                )
            raw_inclusive = tax_config.get("is_tax_inclusive")
            if not isinstance(raw_inclusive, bool):
                raise ValidationDomainException(
                    "Canteen tax inclusive configuration must be a boolean.",
                    code="INVALID_TAX_CONFIG",
                )

            gst = calculate_gst_breakdown(
                subtotal_paise=subtotal_paise,
                gst_rate_percent=raw_rate,
                is_tax_inclusive=raw_inclusive,
            )

            sorted_product_ids = sorted(inv_qty_by_product.keys(), key=lambda x: str(x))
            locked_products = (
                self._intent_repo.lock_inventory_products(sorted_product_ids)
                if sorted_product_ids
                else []
            )
            products_by_id = {prod["id"]: prod for prod in locked_products}

            slot_counts, concurrent_active = self._intent_repo.get_slot_occupancy(
                canteen_id=cmd.canteen_id,
                target_date=target_date,
                now_utc=now_utc,
            )
            total_qty = sum(aggregated_qty.values())
            target_ready_utc, _ = calculate_order_schedule(
                config=config,
                requested_slot_label=slot_label,
                target_date=target_date,
                now_ist=now_ist,
                item_prep_times=prep_times,
                total_quantity=total_qty,
                slot_order_counts=slot_counts,
                concurrent_active_count=concurrent_active,
            )

            for pid in sorted_product_ids:
                prod = products_by_id.get(pid)
                if prod is None:
                    raise NotFoundDomainException(
                        "Linked inventory product not found.",
                        code="PRODUCT_NOT_FOUND",
                    )
                qty_needed = inv_qty_by_product[pid]
                current_stock = int(prod["current_stock"])
                if current_stock < qty_needed:
                    raise InsufficientPaymentStockError(
                        f"Insufficient stock for product '{prod.get('product_name', pid)}'."
                    )
                _, new_stock = apply_stock_movement(
                    current_stock=current_stock,
                    transaction_type="SALE",
                    quantity=qty_needed,
                )
                reserved = self._intent_repo.reserve_inventory_stock(
                    product_id=pid,
                    expected_min_stock=qty_needed,
                    new_stock=new_stock,
                )
                if not reserved:
                    raise InsufficientPaymentStockError(
                        f"Insufficient stock for product '{prod.get('product_name', pid)}'."
                    )
                if new_stock == 0:
                    self._intent_repo.sync_menu_sold_out_for_product(
                        product_id=pid,
                        is_sold_out=True,
                    )

            intent_id = uuid4()
            provider_order_id = f"pi_{intent_id.hex}"
            expires_at = now_utc + timedelta(minutes=HOLD_TTL_MINUTES)
            gst_rate_str = f"{gst.gst_rate_percent:.2f}"

            self._intent_repo.create_intent(
                intent_id=intent_id,
                tenant_id=cmd.tenant_id,
                canteen_id=cmd.canteen_id,
                user_id=cmd.user_id,
                idempotency_key=idem_uuid,
                request_hash=request_hash,
                cart_snapshot={
                    "items": snapshot_items,
                    "slot_label": slot_label,
                    "target_date": target_date.isoformat(),
                    "subtotal_paise": gst.subtotal_paise,
                    "gst_rate_percent": gst_rate_str,
                    "gst_amount_paise": gst.gst_amount_paise,
                    "is_tax_inclusive": gst.is_tax_inclusive,
                    "is_takeaway": bool(cmd.is_takeaway),
                },
                pickup_slot=target_ready_utc,
                subtotal_paise=gst.subtotal_paise,
                gst_rate_percent=gst_rate_str,
                gst_amount_paise=gst.gst_amount_paise,
                amount_paise=gst.total_paise,
                is_tax_inclusive=gst.is_tax_inclusive,
                currency="INR",
                provider=provider,
                provider_order_id=provider_order_id,
                payment_session_id="",
                upi_uri="",
                payment_url="",
                expires_at=expires_at,
                created_at=now_utc,
                status=INTENT_STATUS_CREATED,
            )

            gateway_adapter = _resolve_gateway(self._gateway, provider)
            try:
                session: GatewaySessionResult = gateway_adapter.create_session(
                    provider_order_id=provider_order_id,
                    amount_paise=gst.total_paise,
                    currency="INR",
                    customer_id=str(cmd.user_id),
                    customer_phone=cmd.customer_phone,
                )
            except GatewayAdapterError as exc:
                raise PaymentGatewayError(
                    str(exc),
                    extra={"provider": exc.provider or provider},
                ) from exc

            if not (session.payment_session_id or "").strip():
                raise PaymentGatewayError(
                    "Gateway returned an empty payment session identifier.",
                    extra={"provider": provider},
                )

            pending_intent = self._intent_repo.mark_session_pending(
                intent_id=intent_id,
                provider_order_id=session.provider_order_id or provider_order_id,
                payment_session_id=session.payment_session_id,
                upi_uri=session.upi_uri,
                payment_url=session.payment_url,
            )
            return _session_response(pending_intent, is_replay=False)


def _normalize_token(raw: Any) -> str:
    return str(raw or "").strip().upper().replace(".", "_").replace("-", "_")


def _parse_optional_amount_paise(obj: dict[str, Any]) -> int | None:
    if "amount_paise" in obj and obj["amount_paise"] is not None:
        raw = obj["amount_paise"]
        if isinstance(raw, (bool, float)):
            raise ValidationDomainException("Invalid payment amount_paise.", code="INVALID_AMOUNT")
        try:
            return int(str(raw).strip())
        except (ValueError, TypeError) as exc:
            raise ValidationDomainException("Invalid payment amount_paise.", code="INVALID_AMOUNT") from exc
    for key in ("paid_amount", "amount", "payment_amount"):
        if obj.get(key) is not None:
            return rupees_to_paise_exact(obj[key])
    return None


def _classify_gateway_event(event_type: str, raw_status: str) -> str:
    etype = _normalize_token(event_type)
    status_tok = _normalize_token(raw_status)
    combined = {etype, status_tok}

    if "REFUND" in etype or "REFUND" in status_tok:
        if (
            combined & REFUND_CONFIRMED_EVENT_STATUSES
            or status_tok in {"SUCCEEDED", "COMPLETED"}
        ):
            return "REFUND_CONFIRMED"
        if (
            combined & REFUND_PENDING_EVENT_STATUSES
            or status_tok in {"PENDING", "PROCESSING", "INITIATED", "ACCEPTED"}
        ):
            return "REFUND_PENDING"
        raise ValidationDomainException(
            f"Unsupported refund event status '{raw_status or event_type}'.",
            code="UNSUPPORTED_WEBHOOK_EVENT",
        )

    if combined & PAID_EVENT_STATUSES:
        return "PAID"
    if combined & TERMINAL_GATEWAY_EXPIRED_STATUSES:
        return "EXPIRED"
    if combined & TERMINAL_GATEWAY_FAILURE_STATUSES:
        return "FAILED"
    if status_tok in {"ACTIVE", "PENDING", "AUTHORIZED", "CREATED", "OPEN", ""}:
        return "PENDING"
    raise ValidationDomainException(
        f"Unsupported payment event status '{raw_status or event_type}'.",
        code="UNSUPPORTED_WEBHOOK_EVENT",
    )


def _extract_webhook_tx_ref(
    entity_obj: dict[str, Any],
    payload: dict[str, Any],
    *,
    provider_order_id: str,
) -> str | None:
    containers: list[dict[str, Any]] = [entity_obj]
    payments_list = entity_obj.get("payments")
    if isinstance(payments_list, list) and payments_list:
        if isinstance(payments_list[0], dict):
            containers.append(payments_list[0])
    if payload is not entity_obj:
        containers.append(payload)
    for container in containers:
        for key in (
            "transaction_reference_number",
            "payment_id",
            "transaction_id",
            "bank_reference_number",
            "reference_number",
            "rrn",
            "utr",
        ):
            raw_val = container.get(key)
            if raw_val is not None:
                cleaned = str(raw_val).strip()
                if cleaned and cleaned != provider_order_id:
                    return cleaned
    return None


def _reconcile_locked_intent(
    *,
    intent_repo: PaymentIntentRepository,
    locked: dict[str, Any],
    event_kind: str,
    provider_order_id: str,
    paid_amount_paise: int | None,
    currency: str | None,
    now_utc: datetime,
    settlement_handler: Callable[[dict[str, Any], Any], UUID | None] | None,
    settlement_context: Any,
    transaction_reference_number: str | None = None,
) -> dict[str, Any]:
    current_status = locked["status"]
    if event_kind == "PENDING":
        return locked

    if event_kind == "PAID":
        if not provider_order_id or provider_order_id != locked["provider_order_id"]:
            raise ValidationDomainException(
                "Provider order reference does not match payment intent.",
                code="PROVIDER_REFERENCE_MISMATCH",
            )
        expected_currency = (locked.get("currency") or "INR").strip().upper()
        actual_currency = (currency or "").strip().upper()
        amount_matches = (
            paid_amount_paise is not None and paid_amount_paise == int(locked["amount_paise"])
        )
        currency_matches = actual_currency == expected_currency

        if current_status == INTENT_STATUS_PAID:
            if amount_matches and currency_matches:
                if locked.get("order_id") is None and settlement_handler is not None:
                    settled_order_id = settlement_handler(locked, settlement_context)
                    return (
                        intent_repo.update_intent_reconciliation(
                            intent_id=locked["id"],
                            status=INTENT_STATUS_PAID,
                            order_id=settled_order_id,
                        )
                        or locked
                    )
                return locked
            raise ValidationDomainException(
                "Mismatched payment details received for already settled intent.",
                code="PAYMENT_MISMATCH",
            )

        if current_status == INTENT_STATUS_PENDING:
            if not amount_matches or not currency_matches:
                validate_payment_status_transition(current_status, PaymentStatus.REFUND_REQUIRED)
                return (
                    intent_repo.update_intent_reconciliation(
                        intent_id=locked["id"],
                        status=INTENT_STATUS_REFUND_REQUIRED,
                        order_id=None,
                        transaction_reference_number=transaction_reference_number,
                    )
                    or locked
                )

            validate_payment_status_transition(current_status, PaymentStatus.PAID)
            settled_order_id: UUID | None = locked.get("order_id")
            if settlement_handler is not None and settled_order_id is None:
                settled_order_id = settlement_handler(locked, settlement_context)
            return (
                intent_repo.update_intent_reconciliation(
                    intent_id=locked["id"],
                    status=INTENT_STATUS_PAID,
                    order_id=settled_order_id,
                    transaction_reference_number=transaction_reference_number,
                )
                or locked
            )

        validate_payment_status_transition(current_status, PaymentStatus.PAID)
        return locked

    if event_kind in ("EXPIRED", "FAILED"):
        target = INTENT_STATUS_EXPIRED if event_kind == "EXPIRED" else INTENT_STATUS_FAILED
        if current_status == INTENT_STATUS_PENDING:
            return (
                intent_repo.expire_intent_and_release_stock(
                    intent_id=locked["id"],
                    now_utc=now_utc,
                    target_status=target,
                )
                or locked
            )
        if current_status == target:
            return locked
        validate_payment_status_transition(current_status, target)
        return locked

    if event_kind == "REFUND_PENDING":
        if current_status not in (INTENT_STATUS_PAID, INTENT_STATUS_REFUND_REQUIRED):
            validate_payment_status_transition(current_status, PaymentStatus.REFUNDED)
        return locked

    if event_kind == "REFUND_CONFIRMED":
        if provider_order_id and provider_order_id != locked["provider_order_id"]:
            raise ValidationDomainException(
                "Provider order reference does not match payment intent.",
                code="PROVIDER_REFERENCE_MISMATCH",
            )
        expected_currency = (locked.get("currency") or "INR").strip().upper()
        if currency is not None and currency.strip().upper() != expected_currency:
            raise ValidationDomainException(
                "Currency mismatch on refund confirmation.",
                code="CURRENCY_MISMATCH",
            )
        if current_status == INTENT_STATUS_REFUNDED:
            return locked
        validate_payment_status_transition(current_status, PaymentStatus.REFUNDED)
        updated = (
            intent_repo.update_intent_reconciliation(
                intent_id=locked["id"],
                status=INTENT_STATUS_REFUNDED,
                order_id=None,
            )
            or locked
        )
        if hasattr(intent_repo, "record_refund_ledger_entry"):
            intent_repo.record_refund_ledger_entry(
                intent=updated,
                order_id=updated.get("order_id"),
                now_utc=now_utc,
            )
        return updated

    raise ValidationDomainException(
        f"Unsupported reconciliation event '{event_kind}'.",
        code="UNSUPPORTED_WEBHOOK_EVENT",
    )


class GetPaymentIntentStatusUseCase:
    """Return payment intent status, expiring overdue holds or reconciling active ones."""

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        intent_repo: PaymentIntentRepository,
        gateway: PaymentGatewayPort | dict[str, PaymentGatewayPort],
        settlement_handler: Callable[[dict[str, Any], GatewayStatusResult], UUID | None]
        | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._intent_repo = intent_repo
        self._gateway = gateway
        self._settlement_handler = settlement_handler

    def execute(
        self,
        *,
        tenant_id: UUID,
        actor_user_id: UUID,
        intent_id: UUID,
        now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        current_utc = _ensure_utc(now_utc or datetime.now(UTC))

        intent = self._intent_repo.get_by_id(intent_id)
        if intent is None or intent["tenant_id"] != tenant_id:
            raise NotFoundDomainException(
                "Payment intent not found.",
                code="PAYMENT_INTENT_NOT_FOUND",
            )
        if intent["user_id"] != actor_user_id:
            raise ForbiddenDomainException(
                "You do not have permission to access this payment intent."
            )

        if intent["status"] != INTENT_STATUS_PENDING:
            return {
                "status": intent["status"],
                "order_id": str(intent["order_id"]) if intent.get("order_id") else None,
            }

        expires_at = _ensure_utc(intent["expires_at"])
        if current_utc >= expires_at:
            with self._uow_factory():
                expired = self._intent_repo.expire_intent_and_release_stock(
                    intent_id=intent_id,
                    now_utc=current_utc,
                    target_status=INTENT_STATUS_EXPIRED,
                )
            final_intent = expired or intent
            return {
                "status": final_intent["status"],
                "order_id": str(final_intent["order_id"])
                if final_intent.get("order_id")
                else None,
            }

        gateway_adapter = _resolve_gateway(self._gateway, intent["provider"])
        try:
            gw_status: GatewayStatusResult = gateway_adapter.fetch_status(
                provider_order_id=intent["provider_order_id"]
            )
        except GatewayAdapterError as exc:
            raise PaymentGatewayError(
                str(exc),
                extra={"provider": exc.provider or intent["provider"]},
            ) from exc

        with self._uow_factory():
            locked = self._intent_repo.get_by_id(intent_id, for_update=True)
            if locked is None:
                raise NotFoundDomainException(
                    "Payment intent not found.",
                    code="PAYMENT_INTENT_NOT_FOUND",
                )
            if locked["status"] != INTENT_STATUS_PENDING:
                return {
                    "status": locked["status"],
                    "order_id": str(locked["order_id"]) if locked.get("order_id") else None,
                }

            post_gw_utc = _ensure_utc(now_utc or datetime.now(UTC))
            locked_expires_at = _ensure_utc(locked["expires_at"])
            if post_gw_utc >= locked_expires_at:
                expired = self._intent_repo.expire_intent_and_release_stock(
                    intent_id=intent_id,
                    now_utc=post_gw_utc,
                    target_status=INTENT_STATUS_EXPIRED,
                )
                final_intent = expired or locked
                return {
                    "status": final_intent["status"],
                    "order_id": str(final_intent["order_id"])
                    if final_intent.get("order_id")
                    else None,
                }

            if gw_status.is_paid:
                event_kind = "PAID"
            else:
                raw_upper = _normalize_token(gw_status.raw_status)
                if raw_upper in TERMINAL_GATEWAY_EXPIRED_STATUSES:
                    event_kind = "EXPIRED"
                elif raw_upper in TERMINAL_GATEWAY_FAILURE_STATUSES:
                    event_kind = "FAILED"
                elif raw_upper in REFUND_CONFIRMED_EVENT_STATUSES:
                    event_kind = "REFUND_CONFIRMED"
                else:
                    event_kind = "PENDING"

            updated = _reconcile_locked_intent(
                intent_repo=self._intent_repo,
                locked=locked,
                event_kind=event_kind,
                provider_order_id=gw_status.provider_order_id,
                paid_amount_paise=gw_status.paid_amount_paise,
                currency=gw_status.currency,
                now_utc=post_gw_utc,
                settlement_handler=self._settlement_handler,
                settlement_context=gw_status,
                transaction_reference_number=gw_status.transaction_reference_number,
            )

        final_intent = updated or locked
        return {
            "status": final_intent["status"],
            "order_id": str(final_intent["order_id"]) if final_intent.get("order_id") else None,
        }


def _extract_zoho_entity_object(payload: dict[str, Any]) -> dict[str, Any]:
    event_obj = (
        payload.get("event_object")
        or payload.get("data")
        or payload.get("payload")
        or payload
    )
    if not isinstance(event_obj, dict):
        event_obj = payload

    entity_obj = (
        event_obj.get("payments_session")
        or event_obj.get("payment")
        or event_obj.get("refund")
        or event_obj.get("payment_link")
        or event_obj
    )
    if not isinstance(entity_obj, dict):
        return event_obj
    return entity_obj


class VerifyZohoWebhookUseCase:
    """Verify Zoho webhook HMAC signature/timestamp and atomically deduplicate event_id."""

    def __init__(self, webhook_repo: PaymentWebhookEventRepository) -> None:
        self._webhook_repo = webhook_repo

    def execute(
        self,
        *,
        raw_body: bytes,
        signature_header: str,
        webhook_secret: str,
        now_ms: int | None = None,
    ) -> dict[str, Any]:
        if not webhook_secret or not verify_zoho_signature(
            raw_body,
            signature_header,
            webhook_secret,
            now_ms=now_ms,
        ):
            raise WebhookSignatureError()

        try:
            payload = json.loads(raw_body.decode("utf-8"), parse_float=Decimal)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValidationDomainException(
                "Webhook payload must be valid UTF-8 JSON.",
                code="INVALID_WEBHOOK_PAYLOAD",
            ) from exc

        if not isinstance(payload, dict):
            raise ValidationDomainException(
                "Webhook payload must be a JSON object.",
                code="INVALID_WEBHOOK_PAYLOAD",
            )

        raw_event_id = payload.get("event_id")
        if isinstance(raw_event_id, bool) or not isinstance(raw_event_id, (str, int)):
            raise ValidationDomainException(
                "Webhook payload missing valid event_id.",
                code="INVALID_WEBHOOK_PAYLOAD",
            )
        provider_event_id = str(raw_event_id).strip()
        if not provider_event_id:
            raise ValidationDomainException(
                "Webhook payload missing valid event_id.",
                code="INVALID_WEBHOOK_PAYLOAD",
            )

        raw_event_type = payload.get("event_type")
        if not isinstance(raw_event_type, str) or not raw_event_type.strip():
            raise ValidationDomainException(
                "Webhook payload missing valid event_type.",
                code="INVALID_WEBHOOK_PAYLOAD",
            )
        event_type = raw_event_type.strip()

        entity_obj = _extract_zoho_entity_object(payload)
        provider_order_id = str(
            entity_obj.get("reference_id")
            or entity_obj.get("provider_order_id")
            or payload.get("reference_id")
            or payload.get("provider_order_id")
            or ""
        ).strip()

        serializable_payload = json.loads(raw_body.decode("utf-8"))
        is_new = self._webhook_repo.record_webhook_event_if_new(
            provider="ZOHO_PAY",
            provider_event_id=provider_event_id,
            provider_order_id=provider_order_id,
            event_type=event_type,
            raw_payload=serializable_payload,
            signature_valid=True,
            processed_at=None,
        )
        if not is_new:
            return {
                "status": "duplicate",
                "duplicate": True,
                "event_id": provider_event_id,
                "event_type": event_type,
                "provider_order_id": provider_order_id,
            }

        return {
            "status": "accepted",
            "duplicate": False,
            "event_id": provider_event_id,
            "event_type": event_type,
            "provider_order_id": provider_order_id,
            "payload": payload,
        }


class PromotePaymentIntentToOrderUseCase:
    """Create one paid order from a verified, amount-matched payment intent."""

    def __init__(self, order_repo: PaymentIntentOrderPromotionRepository) -> None:
        self._order_repo = order_repo

    def execute(
        self,
        intent: dict[str, Any],
        payment_event: dict[str, Any],
    ) -> UUID:
        paid_amount_paise = _parse_optional_amount_paise(payment_event)
        expected_currency = str(intent.get("currency") or "INR").strip().upper()
        actual_currency = str(payment_event.get("currency") or "").strip().upper()
        if (
            paid_amount_paise != int(intent["amount_paise"])
            or actual_currency != expected_currency
        ):
            raise ValidationDomainException(
                "Payment amount or currency does not match the payment intent.",
                code="PAYMENT_MISMATCH",
            )

        snapshot = intent.get("cart_snapshot")
        if isinstance(snapshot, dict):
            raw_items = snapshot.get("items")
            pickup_time = str(snapshot.get("slot_label") or "")
            is_takeaway = bool(snapshot.get("is_takeaway", False))
        elif isinstance(snapshot, list):
            raw_items = snapshot
            pickup_time = ""
            is_takeaway = False
        else:
            raw_items = None
            pickup_time = ""
            is_takeaway = False
        if not isinstance(raw_items, list) or not raw_items:
            raise ValidationDomainException(
                "Payment intent has no order items to promote.",
                code="INVALID_PAYMENT_INTENT_SNAPSHOT",
            )

        order_items: list[dict[str, Any]] = []
        for item in raw_items:
            if not isinstance(item, dict):
                raise ValidationDomainException(
                    "Payment intent contains an invalid order item.",
                    code="INVALID_PAYMENT_INTENT_SNAPSHOT",
                )
            try:
                menu_item_id = UUID(str(item["menu_item_id"]))
                quantity = item["quantity"]
                unit_price_paise = item["unit_price_paise"]
                if (
                    isinstance(quantity, bool)
                    or not isinstance(quantity, int)
                    or isinstance(unit_price_paise, bool)
                    or not isinstance(unit_price_paise, int)
                ):
                    raise ValueError
                unit_price = Decimal(unit_price_paise) / Decimal(100)
                if quantity < 1 or unit_price < 0:
                    raise ValueError
            except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
                raise ValidationDomainException(
                    "Payment intent contains an invalid order item.",
                    code="INVALID_PAYMENT_INTENT_SNAPSHOT",
                ) from exc
            order_items.append(
                {
                    "menu_item_id": menu_item_id,
                    "quantity": quantity,
                    "unit_price": unit_price,
                }
            )

        pickup_slot = intent.get("pickup_slot")
        if isinstance(pickup_slot, str):
            try:
                pickup_slot = datetime.fromisoformat(
                    str(pickup_slot).replace("Z", "+00:00")
                )
            except ValueError as exc:
                raise ValidationDomainException(
                    "Payment intent has an invalid pickup time.",
                    code="INVALID_PAYMENT_INTENT_SNAPSHOT",
                ) from exc
        elif not callable(getattr(pickup_slot, "astimezone", None)):
            raise ValidationDomainException(
                "Payment intent has an invalid pickup time.",
                code="INVALID_PAYMENT_INTENT_SNAPSHOT",
            )
        pickup_slot = _ensure_utc(pickup_slot)
        if not pickup_time:
            pickup_time = pickup_slot.astimezone(IST).strftime("%H:%M")

        created = self._order_repo.create_order_for_payment_intent(
            intent_id=UUID(str(intent["id"])),
            tenant_id=UUID(str(intent["tenant_id"])),
            canteen_id=UUID(str(intent["canteen_id"])),
            user_id=UUID(str(intent["user_id"])),
            pickup_slot=pickup_slot,
            pickup_time=pickup_time,
            subtotal_amount=Decimal(int(intent["subtotal_paise"])) / Decimal(100),
            total_tax_amount=Decimal(int(intent["gst_amount_paise"])) / Decimal(100),
            total_amount=Decimal(int(intent["amount_paise"])) / Decimal(100),
            items=order_items,
            is_takeaway=is_takeaway,
        )
        return UUID(str(created["id"]))


class ProcessPaymentWebhookUseCase:
    """Reconcile verified Zoho webhook events against payment intents."""

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        intent_repo: PaymentIntentRepository,
        settlement_handler: Callable[[dict[str, Any], dict[str, Any]], UUID | None]
        | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._intent_repo = intent_repo
        self._settlement_handler = settlement_handler

    def reconcile_verified_event(
        self,
        *,
        payload: dict[str, Any],
        provider_event_id: str,
        event_type: str,
        provider_order_id: str,
        now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        if not provider_order_id:
            raise ValidationDomainException(
                "Webhook payload missing provider order reference.",
                code="INVALID_WEBHOOK_PAYLOAD",
            )

        entity_obj = _extract_zoho_entity_object(payload)
        raw_status = str(entity_obj.get("status") or payload.get("status") or "").strip()
        event_kind = _classify_gateway_event(event_type, raw_status)
        paid_amount_paise = _parse_optional_amount_paise(entity_obj)
        currency = str(entity_obj.get("currency") or payload.get("currency") or "").strip()
        current_utc = _ensure_utc(now_utc or datetime.now(UTC))

        with self._uow_factory():
            locked = self._intent_repo.get_by_provider_order_id(
                provider_order_id,
                for_update=True,
            )
            if locked is None:
                raise NotFoundDomainException(
                    "Payment intent not found.",
                    code="PAYMENT_INTENT_NOT_FOUND",
                )

            if (
                event_kind == "PAID"
                and self._settlement_handler is None
                and locked.get("order_id") is None
            ):
                raise DomainException(
                    "Payment intent order promotion is not configured.",
                    code="PAYMENT_PROMOTION_UNAVAILABLE",
                    http_status=500,
                )

            updated = _reconcile_locked_intent(
                intent_repo=self._intent_repo,
                locked=locked,
                event_kind=event_kind,
                provider_order_id=provider_order_id,
                paid_amount_paise=paid_amount_paise,
                currency=currency,
                now_utc=current_utc,
                settlement_handler=self._settlement_handler,
                settlement_context=entity_obj,
                transaction_reference_number=_extract_webhook_tx_ref(
                    entity_obj,
                    payload,
                    provider_order_id=provider_order_id,
                ),
            )
            self._intent_repo.mark_webhook_event_processed(
                provider="ZOHO_PAY",
                provider_event_id=provider_event_id,
                processed_at=current_utc,
            )

        return {
            "status": updated["status"],
            "order_id": str(updated["order_id"]) if updated.get("order_id") else None,
            "duplicate": False,
        }

    def execute(
        self,
        *,
        raw_body: bytes,
        signature_header: str,
        webhook_secret: str,
        now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        now_ms = (
            int(_ensure_utc(now_utc).timestamp() * 1000)
            if now_utc is not None
            else None
        )
        with self._uow_factory():
            verified = VerifyZohoWebhookUseCase(self._intent_repo).execute(
                raw_body=raw_body,
                signature_header=signature_header,
                webhook_secret=webhook_secret,
                now_ms=now_ms,
            )
            if verified["duplicate"]:
                provider_order_id = verified.get("provider_order_id", "")
                intent = (
                    self._intent_repo.get_by_provider_order_id(provider_order_id)
                    if provider_order_id
                    else None
                )
                return {
                    "status": "duplicate",
                    "order_id": (
                        str(intent["order_id"])
                        if intent and intent.get("order_id")
                        else None
                    ),
                    "duplicate": True,
                }

            return self.reconcile_verified_event(
                payload=verified["payload"],
                provider_event_id=verified["event_id"],
                event_type=verified["event_type"],
                provider_order_id=verified["provider_order_id"],
                now_utc=now_utc,
            )


class ConfirmPaymentRefundUseCase:
    """Apply provider-confirmed refund outcome without marking pending refunds complete."""

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        intent_repo: PaymentIntentRepository,
    ) -> None:
        self._uow_factory = uow_factory
        self._intent_repo = intent_repo

    def execute(
        self,
        *,
        intent_id: UUID,
        refund_status: str,
        provider_order_id: str | None = None,
        currency: str | None = None,
        now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        current_utc = _ensure_utc(now_utc or datetime.now(UTC))
        event_kind = _classify_gateway_event("REFUND", refund_status)
        if event_kind not in ("REFUND_CONFIRMED", "REFUND_PENDING"):
            raise ValidationDomainException(
                f"Invalid refund confirmation status '{refund_status}'.",
                code="INVALID_REFUND_STATUS",
            )

        with self._uow_factory():
            locked = self._intent_repo.get_by_id(intent_id, for_update=True)
            if locked is None:
                raise NotFoundDomainException(
                    "Payment intent not found.",
                    code="PAYMENT_INTENT_NOT_FOUND",
                )
            updated = _reconcile_locked_intent(
                intent_repo=self._intent_repo,
                locked=locked,
                event_kind=event_kind,
                provider_order_id=provider_order_id or locked["provider_order_id"],
                paid_amount_paise=None,
                currency=currency,
                now_utc=current_utc,
                settlement_handler=None,
                settlement_context=None,
            )
        return {
            "status": updated["status"],
            "order_id": str(updated["order_id"]) if updated.get("order_id") else None,
        }


class RefundOrderPaymentUseCase:
    """Transition PAID order intents to REFUND_REQUIRED, invoke Zoho refund, and reconcile."""

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        intent_repo: PaymentIntentRepository,
        gateway: PaymentGatewayPort | dict[str, PaymentGatewayPort],
    ) -> None:
        self._uow_factory = uow_factory
        self._intent_repo = intent_repo
        self._gateway = gateway

    def mark_refund_required_for_order(
        self,
        *,
        order: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Inside an active UoW, mark an eligible PAID payment intent as REFUND_REQUIRED."""
        order_id = order["id"]
        intent: dict[str, Any] | None = None
        if hasattr(self._intent_repo, "get_by_order_id"):
            intent = self._intent_repo.get_by_order_id(order_id, for_update=True)
        if intent is None and order.get("payment_intent_id") is not None:
            intent = self._intent_repo.get_by_id(
                order["payment_intent_id"], for_update=True
            )
        if intent is None:
            return None

        if (
            intent["tenant_id"] != order["tenant_id"]
            or intent["user_id"] != order["user_id"]
            or intent["canteen_id"] != order["canteen_id"]
            or intent.get("order_id") not in (None, order_id)
        ):
            logger.warning(
                "Skipping refund transition due to ownership mismatch for order=%s intent=%s",
                order_id,
                intent["id"],
            )
            return None

        current_status = intent["status"]
        if current_status == INTENT_STATUS_REFUND_REQUIRED:
            return intent
        if current_status != INTENT_STATUS_PAID:
            return None

        validate_payment_status_transition(current_status, PaymentStatus.REFUND_REQUIRED)
        return (
            self._intent_repo.update_intent_reconciliation(
                intent_id=intent["id"],
                status=INTENT_STATUS_REFUND_REQUIRED,
                order_id=order_id,
            )
            or intent
        )

    def initiate_and_reconcile_refund(
        self,
        *,
        intent_id: UUID,
        order_id: UUID | None = None,
        reason: str = "order_cancelled",
        now_utc: datetime | None = None,
    ) -> dict[str, Any] | None:
        """Post-commit: idempotently call gateway initiate_refund and reconcile REFUNDED."""
        current_utc = _ensure_utc(now_utc or datetime.now(UTC))
        intent = self._intent_repo.get_by_id(intent_id, for_update=False)
        if intent is None or intent["status"] != INTENT_STATUS_REFUND_REQUIRED:
            return intent

        refund_id = f"refund-{intent['id']}"
        cleaned_reason = (reason or "order_cancelled").strip()[:120] or "order_cancelled"
        gateway = _resolve_gateway(self._gateway, intent["provider"])

        try:
            raw_result = gateway.initiate_refund(
                provider_order_id=intent["provider_order_id"],
                refund_id=refund_id,
                amount_paise=int(intent["amount_paise"]),
                reason=cleaned_reason,
            )
        except GatewayAdapterError as exc:
            logger.warning(
                "Gateway refund initiation deferred for intent=%s order=%s status_code=%s",
                intent["id"],
                order_id or intent.get("order_id"),
                exc.status_code,
            )
            return intent
        except Exception as exc:
            logger.warning(
                "Unexpected refund initiation error for intent=%s order=%s error=%s",
                intent["id"],
                order_id or intent.get("order_id"),
                type(exc).__name__,
            )
            return intent

        refund_ref: str = ""
        if isinstance(raw_result, dict):
            refund_obj = raw_result.get("refund") if isinstance(raw_result.get("refund"), dict) else raw_result
            refund_ref = str(
                refund_obj.get("refund_id") or refund_obj.get("reference_number") or ""
            ).strip()
            raw_status = str(refund_obj.get("status") or "").strip().upper()
            if raw_status:
                kind = _classify_gateway_event("REFUND", raw_status)
                if kind != "REFUND_CONFIRMED":
                    return intent
        else:
            refund_ref = str(raw_result or "").strip()

        if not refund_ref:
            return intent

        with self._uow_factory():
            locked = self._intent_repo.get_by_id(intent["id"], for_update=True)
            if locked is None:
                return None
            if locked["status"] == INTENT_STATUS_REFUNDED:
                return locked
            validate_payment_status_transition(locked["status"], PaymentStatus.REFUNDED)
            updated = (
                self._intent_repo.update_intent_reconciliation(
                    intent_id=locked["id"],
                    status=INTENT_STATUS_REFUNDED,
                    order_id=order_id or locked.get("order_id"),
                    transaction_reference_number=refund_ref,
                )
                or locked
            )
            if hasattr(self._intent_repo, "record_refund_ledger_entry"):
                self._intent_repo.record_refund_ledger_entry(
                    intent=updated,
                    order_id=order_id or updated.get("order_id"),
                    now_utc=current_utc,
                )
            return updated
