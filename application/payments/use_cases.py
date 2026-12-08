"""Payment intent creation and status reconciliation use cases (PRD 6B - BE 1)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
from typing import Any, Callable, Protocol, runtime_checkable
from uuid import UUID, uuid4

from application.canteens.consumer_use_cases import (
    config_entity_from_row,
    verify_canteen_in_tenant,
)
from application.common.uow import UnitOfWork
from application.payments.ports import (
    GatewayAdapterError,
    GatewaySessionResult,
    GatewayStatusResult,
    PaymentGatewayPort,
)
from application.ports import (
    InventoryRepository,
    NotificationRepository,
    OrderRepository,
    PushNotificationGateway,
)
from domain.accounts.policies import StrikePolicy
from domain.canteens.entities import apply_stock_movement
from domain.canteens.scheduling import IST, calculate_order_schedule, compute_prep_minutes
from domain.common.exceptions import (
    ConflictDomainException,
    DomainException,
    ForbiddenDomainException,
    ItemSoldOutException,
    NotFoundDomainException,
    UnauthorizedDomainException,
    ValidationDomainException,
)
from domain.payments.webhook_security import verify_zoho_signature

HOLD_TTL_MINUTES = 5
HOLD_TTL_SECONDS = HOLD_TTL_MINUTES * 60
VALID_PROVIDERS: frozenset[str] = frozenset({"ZOHO_PAY"})

INTENT_STATUS_INITIATED = "INITIATED"
INTENT_STATUS_CONFIRMED = "CONFIRMED"
INTENT_STATUS_FAILED = "FAILED"
INTENT_STATUS_EXPIRED = "EXPIRED"
INTENT_STATUS_REFUND_REQUIRED = "REFUND_REQUIRED"

TERMINAL_GATEWAY_FAILURE_STATUSES: frozenset[str] = frozenset(
    {"FAILED", "CANCELLED", "CANCELED", "TERMINATED", "USER_DROPPED", "VOID"}
)
TERMINAL_GATEWAY_EXPIRED_STATUSES: frozenset[str] = frozenset({"EXPIRED"})

_WEBHOOK_PAID_STATUSES: frozenset[str] = frozenset({"PAID", "SUCCEEDED", "CAPTURED", "COMPLETED"})
_WEBHOOK_SUCCESS_EVENTS: frozenset[str] = frozenset(
    {
        "PAYMENT_SUCCEEDED",
        "PAYMENT.SUCCEEDED",
        "PAYMENT_CAPTURED",
        "PAYMENT.CAPTURED",
        "PAYMENT_SUCCESS",
        "PAYMENT.SUCCESS",
        "PAYMENTS_SESSION.PAID",
        "PAYMENT_SESSION.PAID",
        "PAYMENT_LINK.PAID",
        "PAID",
        "SUCCEEDED",
        "CAPTURED",
        "COMPLETED",
    }
)
_WEBHOOK_FAILURE_EVENTS: frozenset[str] = frozenset(
    {
        "PAYMENT_FAILED",
        "PAYMENT.FAILED",
        "PAYMENT_CANCELLED",
        "PAYMENT.CANCELLED",
        "PAYMENT_CANCELED",
        "PAYMENT.CANCELED",
        "FAILED",
        "CANCELLED",
        "CANCELED",
    }
)
_WEBHOOK_EXPIRED_EVENTS: frozenset[str] = frozenset(
    {
        "PAYMENT_EXPIRED",
        "PAYMENT.EXPIRED",
        "PAYMENTS_SESSION.EXPIRED",
        "PAYMENT_SESSION.EXPIRED",
        "PAYMENT_LINK.EXPIRED",
        "EXPIRED",
    }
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

    def get_by_payment_session_id(
        self,
        payment_session_id: str,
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
        amount_paise: int,
        currency: str,
        provider: str,
        provider_order_id: str,
        payment_session_id: str,
        upi_uri: str,
        payment_url: str,
        expires_at: datetime,
        created_at: datetime,
    ) -> dict[str, Any]: ...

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
        paid_at: datetime | None = None,
        transaction_reference_number: str | None = None,
    ) -> dict[str, Any] | None: ...

    def has_inventory_transactions_for_order(self, order_id: UUID) -> bool: ...

    def record_paid_payment(
        self,
        *,
        tenant_id: UUID,
        user_id: UUID,
        provider_order_id: str,
        provider_payment_id: str | None,
        amount: Decimal,
        now_utc: datetime,
    ) -> UUID | None: ...

    def get_webhook_event(
        self,
        *,
        provider: str,
        provider_event_id: str,
    ) -> dict[str, Any] | None: ...

    def record_webhook_event(
        self,
        *,
        provider: str,
        provider_event_id: str,
        provider_order_id: str,
        event_type: str,
        raw_payload: dict[str, Any],
        signature_valid: bool,
        processed_at: datetime | None,
    ) -> dict[str, Any] | None: ...


def _quantize_2dp(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _to_paise(amount_rupees: Decimal) -> int:
    return int((amount_rupees * Decimal("100")).to_integral_value(rounding=ROUND_HALF_UP))


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def compute_request_hash(
    *,
    canteen_id: UUID,
    pickup_slot: str,
    sorted_items: list[tuple[UUID, int]],
    is_takeaway: bool = False,
) -> str:
    """Compute canonical SHA-256 hash of (canteen_id, pickup_slot, is_takeaway, sorted_items)."""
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
        canonical = parsed_dt.astimezone(timezone.utc).isoformat()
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
        "upi_uri": intent.get("upi_uri") or "",
        "payment_url": intent.get("payment_url") or "",
        "expires_at": expires_str,
        "amount_paise": int(intent["amount_paise"]),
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
        *,
        hold_ttl_seconds: int = HOLD_TTL_SECONDS,
    ) -> None:
        self._uow_factory = uow_factory
        self._intent_repo = intent_repo
        self._gateway = gateway
        self._hold_ttl_seconds = max(1, int(hold_ttl_seconds))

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
            if entry.quantity <= 0:
                raise ValidationDomainException(
                    "Item quantity must be >= 1.",
                    code="INVALID_QUANTITY",
                )
            aggregated_qty[entry.menu_item_id] = (
                aggregated_qty.get(entry.menu_item_id, 0) + entry.quantity
            )

        sorted_item_ids = sorted(aggregated_qty.keys(), key=lambda x: str(x))
        sorted_items = [(item_id, aggregated_qty[item_id]) for item_id in sorted_item_ids]

        now_utc = _ensure_utc(cmd.now_utc or datetime.now(timezone.utc))
        now_ist = now_utc.astimezone(IST)

        is_takeaway = bool(cmd.is_takeaway)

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
            is_takeaway=is_takeaway,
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
            for item_id in sorted_item_ids:
                item = items_by_id[item_id]
                if item["canteen_id"] != cmd.canteen_id:
                    raise ValidationDomainException(
                        "All checkout items must belong to the target canteen.",
                        code="CROSS_CANTEEN_ITEM",
                    )
                if not item.get("is_available", True) or item.get("is_sold_out", False):
                    raise ItemSoldOutException(item.get("name"))
                prep_times.append(int(item.get("prep_time_minutes", 10)))
                inv_pid = item.get("inv_product_id")
                if inv_pid is not None:
                    inv_qty_by_product[inv_pid] = (
                        inv_qty_by_product.get(inv_pid, 0) + aggregated_qty[item_id]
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
            target_ready_utc, prep_minutes = calculate_order_schedule(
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

            tax_config = self._intent_repo.get_tax_config(cmd.canteen_id) or {}
            default_gst = Decimal(str(tax_config.get("gst_rate_percent", "0.00")))
            is_tax_inclusive = bool(tax_config.get("is_tax_inclusive", True))

            subtotal = Decimal("0.00")
            total_tax = Decimal("0.00")
            snapshot_items: list[dict[str, Any]] = []

            for item_id in sorted_item_ids:
                item = items_by_id[item_id]
                qty = aggregated_qty[item_id]
                unit_price = _quantize_2dp(Decimal(str(item["price"])))
                line_amount = _quantize_2dp(unit_price * qty)
                rate = (
                    Decimal(str(item["gst_rate_percent"]))
                    if item.get("gst_rate_percent") is not None
                    else default_gst
                )
                if rate > Decimal("0.00"):
                    if is_tax_inclusive:
                        base_amount = _quantize_2dp(
                            line_amount / (Decimal("1") + rate / Decimal("100"))
                        )
                        line_tax = line_amount - base_amount
                        subtotal += base_amount
                    else:
                        line_tax = _quantize_2dp(line_amount * rate / Decimal("100"))
                        subtotal += line_amount
                    total_tax += line_tax
                else:
                    subtotal += line_amount

                snapshot_items.append(
                    {
                        "menu_item_id": str(item_id),
                        "inv_product_id": str(item["inv_product_id"])
                        if item.get("inv_product_id")
                        else None,
                        "name": item["name"],
                        "quantity": qty,
                        "unit_price_paise": _to_paise(unit_price),
                        "line_amount_paise": _to_paise(line_amount),
                        "gst_rate_percent": str(rate),
                    }
                )

            total_amount = _quantize_2dp(subtotal + total_tax)
            amount_paise = _to_paise(total_amount)
            if amount_paise <= 0:
                raise ValidationDomainException(
                    "Payment amount must be greater than zero.",
                    code="INVALID_AMOUNT",
                )

            intent_id = uuid4()
            provider_order_id = f"pi_{intent_id.hex}"
            gateway_adapter = _resolve_gateway(self._gateway, provider)
            try:
                session: GatewaySessionResult = gateway_adapter.create_session(
                    provider_order_id=provider_order_id,
                    amount_paise=amount_paise,
                    currency="INR",
                    customer_id=str(cmd.user_id),
                    customer_phone=cmd.customer_phone,
                )
            except GatewayAdapterError as exc:
                raise PaymentGatewayError(
                    str(exc),
                    extra={"provider": exc.provider or provider},
                ) from exc

            expires_at = now_utc + timedelta(seconds=self._hold_ttl_seconds)
            created = self._intent_repo.create_intent(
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
                    "subtotal_paise": _to_paise(subtotal),
                    "total_tax_paise": _to_paise(total_tax),
                    "total_amount_paise": amount_paise,
                    "prep_time_minutes": prep_minutes,
                    "is_takeaway": is_takeaway,
                },
                pickup_slot=target_ready_utc,
                amount_paise=amount_paise,
                currency="INR",
                provider=provider,
                provider_order_id=session.provider_order_id or provider_order_id,
                payment_session_id=session.payment_session_id,
                upi_uri=session.upi_uri,
                payment_url=session.payment_url,
                expires_at=expires_at,
                created_at=now_utc,
            )
            return _session_response(created, is_replay=False)


@dataclass(frozen=True)
class PromotePaymentIntentCommand:
    """Input command for PromotePaymentIntentToOrderUseCase."""

    intent_id: UUID
    transaction_reference_number: str | None = None
    paid_at: datetime | None = None
    paid_amount_paise: int | None = None
    now_utc: datetime | None = None


class PromotePaymentIntentToOrderUseCase:
    """
    Shared atomic operation promoting a paid PaymentIntent into a PLACED order.

    Acquires an exclusive row lock on the PaymentIntent inside transaction.atomic()
    before checking state, finalizes held inventory via `inv_transactions` SALE rows,
    creates the PAID payment and PLACED PublicOrder + PublicOrderItems, and transitions
    the PaymentIntent with `paid_at`, `transaction_reference_number`, and `order_id`.
    """

    def __init__(
        self,
        *,
        uow_factory: Callable[[], UnitOfWork],
        intent_repo: PaymentIntentRepository,
        order_repo: OrderRepository,
        inventory_repo: InventoryRepository,
        notification_repo: NotificationRepository | None = None,
        push_gateway: PushNotificationGateway | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._intent_repo = intent_repo
        self._order_repo = order_repo
        self._inventory_repo = inventory_repo
        self._notification_repo = notification_repo
        self._push_gateway = push_gateway

    def dispatch_push_notification(self, push_payload: dict[str, Any] | None) -> None:
        """Send an order-placed push notification outside active DB transactions."""
        if (
            push_payload is None
            or self._notification_repo is None
            or self._push_gateway is None
        ):
            return
        try:
            tokens = self._notification_repo.list_user_device_tokens(
                user_id=push_payload["user_id"]
            )
            if tokens:
                self._push_gateway.send_push(
                    tokens=tokens,
                    title=f"Order #{push_payload['order_number']} Placed",
                    body=f"Pickup slot: {push_payload['pickup_time']}",
                    data={"order_id": str(push_payload["order_id"])},
                )
        except Exception:
            pass

    def execute(
        self,
        cmd: PromotePaymentIntentCommand,
        *,
        dispatch_push: bool = True,
    ) -> dict[str, Any]:
        push_payload: dict[str, Any] | None = None

        with self._uow_factory():
            now_utc = _ensure_utc(cmd.now_utc or datetime.now(timezone.utc))
            paid_at = _ensure_utc(cmd.paid_at or now_utc)
            now_ist = now_utc.astimezone(IST)
            tx_ref = (cmd.transaction_reference_number or "").strip() or None

            # Lock the PaymentIntent row before reading/modifying promotion state.
            intent = self._intent_repo.get_by_id(cmd.intent_id, for_update=True)
            if intent is None:
                raise NotFoundDomainException(
                    "Payment intent not found.",
                    code="PAYMENT_INTENT_NOT_FOUND",
                )

            if intent.get("order_id") is not None:
                return {
                    "promoted": False,
                    "already_promoted": True,
                    "intent_id": str(intent["id"]),
                    "status": intent["status"],
                    "order_id": str(intent["order_id"]),
                    "order_status": "PLACED",
                    "payment_status": "PAID",
                    "transaction_reference_number": intent.get("transaction_reference_number"),
                    "paid_at": intent.get("paid_at"),
                }

            if intent["status"] not in (INTENT_STATUS_INITIATED, INTENT_STATUS_CONFIRMED):
                return {
                    "promoted": False,
                    "already_promoted": False,
                    "intent_id": str(intent["id"]),
                    "status": intent["status"],
                    "order_id": None,
                    "order_status": None,
                    "payment_status": None,
                    "transaction_reference_number": intent.get("transaction_reference_number"),
                    "paid_at": intent.get("paid_at"),
                }

            if (
                cmd.paid_amount_paise is not None
                and int(cmd.paid_amount_paise) != int(intent["amount_paise"])
            ):
                updated = (
                    self._intent_repo.update_intent_reconciliation(
                        intent_id=intent["id"],
                        status=INTENT_STATUS_REFUND_REQUIRED,
                        order_id=None,
                    )
                    or intent
                )
                return {
                    "promoted": False,
                    "already_promoted": False,
                    "intent_id": str(updated["id"]),
                    "status": updated["status"],
                    "order_id": None,
                    "order_status": None,
                    "payment_status": None,
                    "transaction_reference_number": updated.get("transaction_reference_number"),
                    "paid_at": updated.get("paid_at"),
                }

            snapshot = intent.get("cart_snapshot")
            snapshot_dict = snapshot if isinstance(snapshot, dict) else {}
            raw_items = (
                snapshot_dict.get("items", [])
                if isinstance(snapshot, dict)
                else (snapshot if isinstance(snapshot, list) else [])
            )
            if not raw_items:
                raise ValidationDomainException(
                    "Cannot promote payment intent without cart items.",
                    code="EMPTY_ORDER",
                )

            qty_by_item: dict[UUID, int] = {}
            snapshot_item_by_id: dict[UUID, dict[str, Any]] = {}
            for entry in raw_items:
                if not isinstance(entry, dict):
                    continue
                raw_mid = entry.get("menu_item_id")
                qty = int(entry.get("quantity") or 0)
                if not raw_mid or qty <= 0:
                    continue
                mid = UUID(str(raw_mid))
                qty_by_item[mid] = qty_by_item.get(mid, 0) + qty
                snapshot_item_by_id[mid] = entry

            if not qty_by_item:
                raise ValidationDomainException(
                    "Cannot promote payment intent without valid cart items.",
                    code="EMPTY_ORDER",
                )

            sorted_item_ids = sorted(qty_by_item.keys(), key=lambda x: str(x))
            locked_menu_items = self._intent_repo.lock_menu_items(sorted_item_ids)
            menu_by_id = {m["id"]: m for m in locked_menu_items}
            if len(menu_by_id) != len(sorted_item_ids):
                raise NotFoundDomainException(
                    "One or more menu items were not found.",
                    code="MENU_ITEM_NOT_FOUND",
                )

            inv_qty_by_product: dict[UUID, int] = {}
            prep_times: list[int] = []
            for mid in sorted_item_ids:
                menu_item = menu_by_id[mid]
                if (
                    menu_item["canteen_id"] != intent["canteen_id"]
                    or menu_item["tenant_id"] != intent["tenant_id"]
                ):
                    raise ValidationDomainException(
                        "Payment intent items do not match the target canteen or tenant.",
                        code="CROSS_CANTEEN_ITEM",
                    )
                prep_times.append(int(menu_item.get("prep_time_minutes", 10)))
                snap_entry = snapshot_item_by_id.get(mid, {})
                raw_pid = snap_entry.get("inv_product_id") or menu_item.get("inv_product_id")
                if raw_pid:
                    pid = UUID(str(raw_pid))
                    inv_qty_by_product[pid] = inv_qty_by_product.get(pid, 0) + qty_by_item[mid]

            sorted_product_ids = sorted(inv_qty_by_product.keys(), key=lambda x: str(x))
            if sorted_product_ids:
                locked_products = self._intent_repo.lock_inventory_products(sorted_product_ids)
                products_by_id = {p["id"]: p for p in locked_products}
                for pid in sorted_product_ids:
                    prod = products_by_id.get(pid)
                    if prod is None:
                        raise NotFoundDomainException(
                            "Linked inventory product not found.",
                            code="PRODUCT_NOT_FOUND",
                        )
                    if int(prod["current_stock"]) < 0:
                        raise InsufficientPaymentStockError(
                            f"Invalid held stock state for product '{prod.get('product_name', pid)}'."
                        )

            tax_config = self._intent_repo.get_tax_config(intent["canteen_id"]) or {}
            default_gst = Decimal(str(tax_config.get("gst_rate_percent", "0.00")))
            is_tax_inclusive = bool(tax_config.get("is_tax_inclusive", True))

            subtotal = Decimal("0.00")
            total_tax = Decimal("0.00")
            order_items_payload: list[dict[str, Any]] = []

            for mid in sorted_item_ids:
                menu_item = menu_by_id[mid]
                snap_entry = snapshot_item_by_id.get(mid, {})
                qty = qty_by_item[mid]
                if snap_entry.get("unit_price_paise") is not None:
                    unit_price = _quantize_2dp(
                        Decimal(int(snap_entry["unit_price_paise"])) / Decimal("100")
                    )
                else:
                    unit_price = _quantize_2dp(Decimal(str(menu_item["price"])))
                line_amount = _quantize_2dp(unit_price * qty)

                raw_rate = snap_entry.get("gst_rate_percent")
                if raw_rate is not None:
                    rate = Decimal(str(raw_rate))
                elif menu_item.get("gst_rate_percent") is not None:
                    rate = Decimal(str(menu_item["gst_rate_percent"]))
                else:
                    rate = default_gst

                if rate > Decimal("0.00"):
                    if is_tax_inclusive:
                        base_amount = _quantize_2dp(
                            line_amount / (Decimal("1") + rate / Decimal("100"))
                        )
                        line_tax = line_amount - base_amount
                        subtotal += base_amount
                    else:
                        line_tax = _quantize_2dp(line_amount * rate / Decimal("100"))
                        subtotal += line_amount
                    total_tax += line_tax
                else:
                    subtotal += line_amount

                order_items_payload.append(
                    {
                        "menu_item_id": mid,
                        "item_name": str(snap_entry.get("name") or menu_item["name"]),
                        "quantity": qty,
                        "unit_price": unit_price,
                    }
                )

            if snapshot_dict.get("subtotal_paise") is not None:
                subtotal = _quantize_2dp(
                    Decimal(int(snapshot_dict["subtotal_paise"])) / Decimal("100")
                )
            if snapshot_dict.get("total_tax_paise") is not None:
                total_tax = _quantize_2dp(
                    Decimal(int(snapshot_dict["total_tax_paise"])) / Decimal("100")
                )
            total_amount = _quantize_2dp(
                Decimal(int(intent["amount_paise"])) / Decimal("100")
            )

            pickup_slot_utc = _ensure_utc(intent["pickup_slot"])
            pickup_slot_ist = pickup_slot_utc.astimezone(IST)
            pickup_time = str(
                snapshot_dict.get("slot_label") or pickup_slot_ist.strftime("%H:%M")
            )
            total_qty = sum(qty_by_item.values())
            prep_time_minutes = int(
                snapshot_dict.get("prep_time_minutes")
                or compute_prep_minutes(prep_times, total_qty)
            )
            is_takeaway = bool(snapshot_dict.get("is_takeaway", False))

            order_number = self._order_repo.next_daily_order_number(
                canteen_id=intent["canteen_id"],
                order_date=now_ist.date(),
            )
            payment_id = self._intent_repo.record_paid_payment(
                tenant_id=intent["tenant_id"],
                user_id=intent["user_id"],
                provider_order_id=intent["provider_order_id"],
                provider_payment_id=tx_ref,
                amount=total_amount,
                now_utc=paid_at,
            )
            created_order = self._order_repo.create_order_with_items(
                tenant_id=intent["tenant_id"],
                canteen_id=intent["canteen_id"],
                user_id=intent["user_id"],
                order_number=order_number,
                pickup_time=pickup_time,
                requested_pickup_time=pickup_time,
                target_ready_by_time=pickup_slot_utc,
                prep_time_minutes=prep_time_minutes,
                is_takeaway=is_takeaway,
                idempotency_key=str(intent["id"]),
                subtotal_amount=subtotal,
                total_tax_amount=total_tax,
                total_amount=total_amount,
                items=order_items_payload,
                payment_id=payment_id,
            )

            # Record SALE inventory ledger transactions once without double-deducting held stock.
            if sorted_product_ids and not self._intent_repo.has_inventory_transactions_for_order(
                created_order["id"]
            ):
                for pid in sorted_product_ids:
                    qty_needed = inv_qty_by_product[pid]
                    self._inventory_repo.append_transaction(
                        tenant_id=intent["tenant_id"],
                        canteen_id=intent["canteen_id"],
                        product_id=pid,
                        transaction_type="SALE",
                        quantity=-qty_needed,
                        notes=f"Payment confirmed ({intent['provider_order_id']})",
                        created_by=intent["user_id"],
                        reference_id=created_order["id"],
                    )

            updated_intent = self._intent_repo.update_intent_reconciliation(
                intent_id=intent["id"],
                status=INTENT_STATUS_CONFIRMED,
                order_id=created_order["id"],
                paid_at=paid_at,
                transaction_reference_number=tx_ref,
            )

            if self._notification_repo is not None:
                self._notification_repo.create_notification(
                    user_id=intent["user_id"],
                    order_id=created_order["id"],
                    order_number=order_number,
                    status="PLACED",
                    title=f"Order #{order_number} Placed",
                    message=(
                        f"Payment confirmed. Your order for pickup at {pickup_time} has been placed."
                    ),
                )

            if self._notification_repo is not None and self._push_gateway is not None:
                push_payload = {
                    "user_id": intent["user_id"],
                    "order_id": created_order["id"],
                    "order_number": order_number,
                    "pickup_time": pickup_time,
                }

        if dispatch_push:
            self.dispatch_push_notification(push_payload)

        final_intent = updated_intent or intent
        result = {
            "promoted": True,
            "already_promoted": False,
            "intent_id": str(final_intent["id"]),
            "status": final_intent["status"],
            "order_id": str(created_order["id"]),
            "order_number": order_number,
            "order_status": created_order["status"],
            "payment_status": "PAID",
            "payment_id": str(payment_id) if payment_id else None,
            "transaction_reference_number": final_intent.get("transaction_reference_number"),
            "paid_at": final_intent.get("paid_at"),
        }
        if not dispatch_push and push_payload is not None:
            result["_push_payload"] = push_payload
        return result


def _collect_webhook_containers(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Collect candidate dict containers from a Zoho webhook payload in priority order."""
    containers: list[dict[str, Any]] = []
    for root_key in ("event_object", "data"):
        sub = payload.get(root_key)
        if isinstance(sub, dict):
            for nested_key in ("payment", "payments_session", "payment_link"):
                nested = sub.get(nested_key)
                if isinstance(nested, dict):
                    containers.append(nested)
            containers.append(sub)
    for direct_key in ("payment", "payments_session", "payment_link"):
        direct = payload.get(direct_key)
        if isinstance(direct, dict):
            containers.append(direct)
    containers.append(payload)
    return containers


def _first_non_empty_str(containers: list[dict[str, Any]], keys: tuple[str, ...]) -> str | None:
    for container in containers:
        for key in keys:
            val = container.get(key)
            if val is not None:
                cleaned = str(val).strip()
                if cleaned:
                    return cleaned
    return None


def _extract_webhook_amount_paise(containers: list[dict[str, Any]]) -> int | None:
    for container in containers:
        for key in ("amount_paise", "paid_amount_paise"):
            raw = container.get(key)
            if raw is not None and not isinstance(raw, bool):
                try:
                    return int(raw)
                except (TypeError, ValueError) as exc:
                    raise ValidationDomainException(
                        "Invalid webhook amount_paise.",
                        code="INVALID_WEBHOOK_PAYLOAD",
                    ) from exc
    for container in containers:
        for key in ("paid_amount", "amount", "payment_amount"):
            raw = container.get(key)
            if raw is not None and not isinstance(raw, bool):
                try:
                    rupees = Decimal(str(raw))
                except Exception as exc:
                    raise ValidationDomainException(
                        "Invalid webhook amount.",
                        code="INVALID_WEBHOOK_PAYLOAD",
                    ) from exc
                return int((rupees * Decimal("100")).to_integral_value(rounding=ROUND_HALF_UP))
    return None


@dataclass(frozen=True)
class VerifyZohoWebhookCommand:
    """Input command for VerifyZohoWebhookUseCase."""

    raw_body: bytes
    signature_header: str
    now_utc: datetime | None = None


class VerifyZohoWebhookUseCase:
    """Verify Zoho webhook HMAC signature and promote paid PaymentIntents atomically."""

    def __init__(
        self,
        *,
        uow_factory: Callable[[], UnitOfWork],
        intent_repo: PaymentIntentRepository,
        order_promoter: PromotePaymentIntentToOrderUseCase,
        webhook_secret: str,
    ) -> None:
        self._uow_factory = uow_factory
        self._intent_repo = intent_repo
        self._order_promoter = order_promoter
        self._webhook_secret = (webhook_secret or "").strip()

    def execute(self, cmd: VerifyZohoWebhookCommand) -> dict[str, Any]:
        if not verify_zoho_signature(
            cmd.raw_body,
            cmd.signature_header,
            self._webhook_secret,
        ):
            raise UnauthorizedDomainException("Invalid webhook signature.")

        try:
            decoded_body = cmd.raw_body.decode("utf-8")
            payload = json.loads(decoded_body)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValidationDomainException(
                "Invalid JSON webhook payload.",
                code="INVALID_WEBHOOK_PAYLOAD",
            ) from exc

        if not isinstance(payload, dict):
            raise ValidationDomainException(
                "Webhook payload must be a JSON object.",
                code="INVALID_WEBHOOK_PAYLOAD",
            )

        containers = _collect_webhook_containers(payload)
        provider_order_id = _first_non_empty_str(
            containers, ("reference_id", "provider_order_id", "order_id")
        )
        payment_session_id = _first_non_empty_str(
            containers, ("payments_session_id", "payment_session_id", "payment_link_id")
        )
        if not provider_order_id and not payment_session_id:
            raise ValidationDomainException(
                "Webhook payload missing payment intent reference.",
                code="INVALID_WEBHOOK_PAYLOAD",
            )

        event_type = (
            _first_non_empty_str([payload], ("event_type", "event", "type"))
            or _first_non_empty_str(containers, ("status",))
            or "unknown"
        )
        event_id = (
            _first_non_empty_str([payload], ("event_id", "id"))
            or hashlib.sha256(cmd.raw_body).hexdigest()
        )
        raw_status = (_first_non_empty_str(containers, ("status",)) or "").upper()
        tx_ref = _first_non_empty_str(
            containers,
            (
                "transaction_reference_number",
                "payment_id",
                "transaction_id",
                "bank_reference_number",
                "reference_number",
                "rrn",
                "utr",
            ),
        )
        if tx_ref and provider_order_id and tx_ref == provider_order_id:
            tx_ref = None
        paid_amount_paise = _extract_webhook_amount_paise(containers)
        now_utc = _ensure_utc(cmd.now_utc or datetime.now(timezone.utc))

        upper_event = event_type.strip().upper()
        is_expired_event = (
            upper_event in _WEBHOOK_EXPIRED_EVENTS
            or raw_status in TERMINAL_GATEWAY_EXPIRED_STATUSES
        )
        is_failure_event = (
            upper_event in _WEBHOOK_FAILURE_EVENTS
            or raw_status in TERMINAL_GATEWAY_FAILURE_STATUSES
        )
        is_success_event = not is_expired_event and not is_failure_event and (
            upper_event in _WEBHOOK_SUCCESS_EVENTS
            or upper_event.endswith(".PAID")
            or upper_event.endswith("_PAID")
            or upper_event.endswith(".SUCCEEDED")
            or upper_event.endswith("_SUCCEEDED")
            or upper_event.endswith(".CAPTURED")
            or upper_event.endswith("_CAPTURED")
            or raw_status in _WEBHOOK_PAID_STATUSES
        )

        pending_push_payload: dict[str, Any] | None = None
        with self._uow_factory():
            intent = None
            if provider_order_id:
                intent = self._intent_repo.get_by_provider_order_id(
                    provider_order_id,
                    for_update=True,
                )
            if intent is None and payment_session_id:
                intent = self._intent_repo.get_by_payment_session_id(
                    payment_session_id,
                    for_update=True,
                )
            if intent is None:
                raise NotFoundDomainException(
                    "Payment intent not found.",
                    code="PAYMENT_INTENT_NOT_FOUND",
                )

            existing_event = self._intent_repo.get_webhook_event(
                provider="ZOHO_PAY",
                provider_event_id=event_id,
            )
            if (
                existing_event is not None
                and existing_event.get("processed_at") is not None
                and (not is_success_event or intent.get("order_id") is not None)
            ):
                return {
                    "verified": True,
                    "duplicate_event": True,
                    "promoted": False,
                    "event_id": event_id,
                    "event_type": event_type,
                    "intent_id": str(intent["id"]),
                    "status": intent["status"],
                    "order_id": str(intent["order_id"]) if intent.get("order_id") else None,
                    "transaction_reference_number": intent.get("transaction_reference_number"),
                }

            if is_success_event:
                promotion = self._order_promoter.execute(
                    PromotePaymentIntentCommand(
                        intent_id=intent["id"],
                        transaction_reference_number=tx_ref,
                        paid_at=now_utc,
                        paid_amount_paise=paid_amount_paise,
                        now_utc=now_utc,
                    ),
                    dispatch_push=False,
                )
                pending_push_payload = promotion.pop("_push_payload", None)
                result_payload = {
                    "verified": True,
                    "duplicate_event": False,
                    "promoted": promotion["promoted"],
                    "event_id": event_id,
                    "event_type": event_type,
                    "intent_id": promotion["intent_id"],
                    "status": promotion["status"],
                    "order_id": promotion["order_id"],
                    "order_status": promotion.get("order_status"),
                    "payment_status": promotion.get("payment_status"),
                    "transaction_reference_number": promotion.get(
                        "transaction_reference_number"
                    ),
                }
            elif is_expired_event and intent["status"] == INTENT_STATUS_INITIATED:
                released = (
                    self._intent_repo.expire_intent_and_release_stock(
                        intent_id=intent["id"],
                        now_utc=now_utc,
                        target_status=INTENT_STATUS_EXPIRED,
                    )
                    or intent
                )
                result_payload = {
                    "verified": True,
                    "duplicate_event": False,
                    "promoted": False,
                    "event_id": event_id,
                    "event_type": event_type,
                    "intent_id": str(released["id"]),
                    "status": released["status"],
                    "order_id": str(released["order_id"]) if released.get("order_id") else None,
                    "transaction_reference_number": released.get("transaction_reference_number"),
                }
            elif is_failure_event and intent["status"] == INTENT_STATUS_INITIATED:
                released = (
                    self._intent_repo.expire_intent_and_release_stock(
                        intent_id=intent["id"],
                        now_utc=now_utc,
                        target_status=INTENT_STATUS_FAILED,
                    )
                    or intent
                )
                result_payload = {
                    "verified": True,
                    "duplicate_event": False,
                    "promoted": False,
                    "event_id": event_id,
                    "event_type": event_type,
                    "intent_id": str(released["id"]),
                    "status": released["status"],
                    "order_id": str(released["order_id"]) if released.get("order_id") else None,
                    "transaction_reference_number": released.get("transaction_reference_number"),
                }
            else:
                result_payload = {
                    "verified": True,
                    "duplicate_event": False,
                    "promoted": False,
                    "event_id": event_id,
                    "event_type": event_type,
                    "intent_id": str(intent["id"]),
                    "status": intent["status"],
                    "order_id": str(intent["order_id"]) if intent.get("order_id") else None,
                    "transaction_reference_number": intent.get("transaction_reference_number"),
                }

            self._intent_repo.record_webhook_event(
                provider="ZOHO_PAY",
                provider_event_id=event_id,
                provider_order_id=intent["provider_order_id"],
                event_type=event_type,
                raw_payload=payload,
                signature_valid=True,
                processed_at=now_utc,
            )

        self._order_promoter.dispatch_push_notification(pending_push_payload)
        return result_payload


class GetPaymentIntentStatusUseCase:
    """Return payment intent status, expiring overdue holds or promoting confirmed ones."""

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        intent_repo: PaymentIntentRepository,
        gateway: PaymentGatewayPort | dict[str, PaymentGatewayPort],
        settlement_handler: Callable[[dict[str, Any], GatewayStatusResult], UUID | None]
        | None = None,
        *,
        order_promoter: PromotePaymentIntentToOrderUseCase | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._intent_repo = intent_repo
        self._gateway = gateway
        self._settlement_handler = settlement_handler
        self._order_promoter = order_promoter

    def execute(
        self,
        *,
        tenant_id: UUID,
        actor_user_id: UUID,
        intent_id: UUID,
        now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        current_utc = _ensure_utc(now_utc or datetime.now(timezone.utc))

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

        if (
            intent["status"] != INTENT_STATUS_INITIATED
            and not (intent["status"] == INTENT_STATUS_CONFIRMED and intent.get("order_id") is None)
        ):
            return {
                "status": intent["status"],
                "order_id": str(intent["order_id"]) if intent.get("order_id") else None,
            }

        expires_at = _ensure_utc(intent["expires_at"])
        if intent["status"] == INTENT_STATUS_INITIATED and current_utc > expires_at:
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

        pending_push_payload: dict[str, Any] | None = None
        promoted_result: dict[str, Any] | None = None
        with self._uow_factory():
            locked = self._intent_repo.get_by_id(intent_id, for_update=True)
            if locked is None:
                raise NotFoundDomainException(
                    "Payment intent not found.",
                    code="PAYMENT_INTENT_NOT_FOUND",
                )
            if (
                locked["status"] != INTENT_STATUS_INITIATED
                and not (locked["status"] == INTENT_STATUS_CONFIRMED and locked.get("order_id") is None)
            ):
                return {
                    "status": locked["status"],
                    "order_id": str(locked["order_id"]) if locked.get("order_id") else None,
                }

            post_gw_utc = _ensure_utc(now_utc or datetime.now(timezone.utc))
            locked_expires_at = _ensure_utc(locked["expires_at"])
            if locked["status"] == INTENT_STATUS_INITIATED and post_gw_utc > locked_expires_at:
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
                if self._order_promoter is not None:
                    promoted_result = self._order_promoter.execute(
                        PromotePaymentIntentCommand(
                            intent_id=intent_id,
                            transaction_reference_number=gw_status.transaction_reference_number,
                            paid_at=post_gw_utc,
                            paid_amount_paise=gw_status.paid_amount_paise,
                            now_utc=post_gw_utc,
                        ),
                        dispatch_push=False,
                    )
                    pending_push_payload = promoted_result.pop("_push_payload", None)
                elif gw_status.paid_amount_paise == int(locked["amount_paise"]):
                    settled_order_id: UUID | None = None
                    if self._settlement_handler is not None:
                        settled_order_id = self._settlement_handler(locked, gw_status)
                    updated = self._intent_repo.update_intent_reconciliation(
                        intent_id=intent_id,
                        status=INTENT_STATUS_CONFIRMED,
                        order_id=settled_order_id,
                        paid_at=post_gw_utc,
                        transaction_reference_number=gw_status.transaction_reference_number,
                    )
                else:
                    updated = self._intent_repo.update_intent_reconciliation(
                        intent_id=intent_id,
                        status=INTENT_STATUS_REFUND_REQUIRED,
                        order_id=None,
                    )
            else:
                raw_upper = (gw_status.raw_status or "").strip().upper()
                if raw_upper in TERMINAL_GATEWAY_EXPIRED_STATUSES:
                    updated = self._intent_repo.expire_intent_and_release_stock(
                        intent_id=intent_id,
                        now_utc=post_gw_utc,
                        target_status=INTENT_STATUS_EXPIRED,
                    )
                elif raw_upper in TERMINAL_GATEWAY_FAILURE_STATUSES:
                    updated = self._intent_repo.expire_intent_and_release_stock(
                        intent_id=intent_id,
                        now_utc=post_gw_utc,
                        target_status=INTENT_STATUS_FAILED,
                    )
                else:
                    updated = locked

        if promoted_result is not None and self._order_promoter is not None:
            self._order_promoter.dispatch_push_notification(pending_push_payload)
            return {
                "status": promoted_result["status"],
                "order_id": promoted_result["order_id"],
            }

        final_intent = updated or locked
        return {
            "status": final_intent["status"],
            "order_id": str(final_intent["order_id"]) if final_intent.get("order_id") else None,
        }
