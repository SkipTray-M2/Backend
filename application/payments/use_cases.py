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

HOLD_TTL_MINUTES = 5
VALID_PROVIDERS: frozenset[str] = frozenset({"CASHFREE", "ZOHO_PAY"})

INTENT_STATUS_INITIATED = "INITIATED"
INTENT_STATUS_CONFIRMED = "CONFIRMED"
INTENT_STATUS_FAILED = "FAILED"
INTENT_STATUS_EXPIRED = "EXPIRED"
INTENT_STATUS_REFUND_REQUIRED = "REFUND_REQUIRED"

TERMINAL_GATEWAY_FAILURE_STATUSES: frozenset[str] = frozenset(
    {"FAILED", "CANCELLED", "CANCELED", "TERMINATED", "USER_DROPPED", "VOID"}
)
TERMINAL_GATEWAY_EXPIRED_STATUSES: frozenset[str] = frozenset({"EXPIRED"})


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
    provider: str = "CASHFREE"
    customer_phone: str = "9999999999"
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
) -> str:
    """Compute canonical SHA-256 hash of (canteen_id, pickup_slot, sorted_items)."""
    canonical_payload = {
        "canteen_id": str(canteen_id),
        "pickup_slot": pickup_slot,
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
        provider = (cmd.provider or "CASHFREE").strip().upper()
        if provider not in VALID_PROVIDERS:
            raise ValidationDomainException(
                "provider must be CASHFREE or ZOHO_PAY.",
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

            expires_at = now_utc + timedelta(minutes=HOLD_TTL_MINUTES)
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

        if intent["status"] != INTENT_STATUS_INITIATED:
            return {
                "status": intent["status"],
                "order_id": str(intent["order_id"]) if intent.get("order_id") else None,
            }

        expires_at = _ensure_utc(intent["expires_at"])
        if current_utc > expires_at:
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
            if locked["status"] != INTENT_STATUS_INITIATED:
                return {
                    "status": locked["status"],
                    "order_id": str(locked["order_id"]) if locked.get("order_id") else None,
                }

            post_gw_utc = _ensure_utc(now_utc or datetime.now(timezone.utc))
            locked_expires_at = _ensure_utc(locked["expires_at"])
            if post_gw_utc > locked_expires_at:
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
                if gw_status.paid_amount_paise == int(locked["amount_paise"]):
                    settled_order_id: UUID | None = None
                    if self._settlement_handler is not None:
                        settled_order_id = self._settlement_handler(locked, gw_status)
                    updated = self._intent_repo.update_intent_reconciliation(
                        intent_id=intent_id,
                        status=INTENT_STATUS_CONFIRMED,
                        order_id=settled_order_id,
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

        final_intent = updated or locked
        return {
            "status": final_intent["status"],
            "order_id": str(final_intent["order_id"]) if final_intent.get("order_id") else None,
        }
