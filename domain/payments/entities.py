import hmac
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import Enum
from uuid import UUID

from domain.payments.exceptions import (
    IdempotencyMismatchError,
    InvalidPaymentTransitionError,
)
from domain.payments.gst import (
    GstBreakdown,
    calculate_gst_breakdown,
    normalize_gst_rate_to_bps,
    round_half_up_ratio,
    rupees_to_paise_exact,
)


class PaymentStatus(str, Enum):
    """Payment lifecycle statuses, preserving REFUND_REQUIRED for mismatch reconciliation."""

    CREATED = "CREATED"
    PENDING = "PENDING"
    PAID = "PAID"
    FAILED = "FAILED"
    EXPIRED = "EXPIRED"
    REFUND_REQUIRED = "REFUND_REQUIRED"
    REFUNDED = "REFUNDED"


class PaymentProvider(str, Enum):
    ZOHO_PAY = "ZOHO_PAY"


HOLD_TTL_MINUTES = 5

ACTIVE_HOLD_STATUSES: frozenset[str] = frozenset(
    {PaymentStatus.CREATED.value, PaymentStatus.PENDING.value}
)

TERMINAL_PAYMENT_STATUSES: frozenset[PaymentStatus] = frozenset(
    {PaymentStatus.FAILED, PaymentStatus.EXPIRED, PaymentStatus.REFUNDED}
)

ALLOWED_PAYMENT_STATUS_TRANSITIONS: dict[PaymentStatus, frozenset[PaymentStatus]] = {
    PaymentStatus.CREATED: frozenset({PaymentStatus.PENDING}),
    PaymentStatus.PENDING: frozenset(
        {
            PaymentStatus.PAID,
            PaymentStatus.FAILED,
            PaymentStatus.EXPIRED,
            PaymentStatus.REFUND_REQUIRED,
        }
    ),
    PaymentStatus.PAID: frozenset({PaymentStatus.REFUND_REQUIRED, PaymentStatus.REFUNDED}),
    PaymentStatus.REFUND_REQUIRED: frozenset({PaymentStatus.REFUNDED}),
    PaymentStatus.FAILED: frozenset(),
    PaymentStatus.EXPIRED: frozenset(),
    PaymentStatus.REFUNDED: frozenset(),
}


def parse_payment_status(raw_status: PaymentStatus | str) -> PaymentStatus:
    """Parse a PaymentStatus enum member or reject unknown status values."""
    if isinstance(raw_status, PaymentStatus):
        return raw_status
    try:
        return PaymentStatus(str(raw_status).strip().upper())
    except ValueError as exc:
        raise InvalidPaymentTransitionError(
            f"Unknown payment status '{raw_status}'."
        ) from exc


def validate_payment_status_transition(
    current_status: PaymentStatus | str,
    next_status: PaymentStatus | str,
) -> PaymentStatus:
    """Enforce centralized forward-only payment lifecycle status transitions."""
    current = parse_payment_status(current_status)
    target = parse_payment_status(next_status)
    allowed = ALLOWED_PAYMENT_STATUS_TRANSITIONS.get(current, frozenset())
    if target not in allowed:
        raise InvalidPaymentTransitionError(
            f"Invalid payment status transition from '{current.value}' to '{target.value}'."
        )
    return target


def compute_hold_expiry(created_at: datetime) -> datetime:
    """Return the expiry time five minutes after creation."""
    return created_at + timedelta(minutes=HOLD_TTL_MINUTES)


@dataclass(frozen=True)
class PaymentIntentEntity:
    id: UUID
    tenant_id: UUID
    canteen_id: UUID
    user_id: UUID
    idempotency_key: str
    request_hash: str
    cart_snapshot: list[dict]
    pickup_slot: datetime
    subtotal_paise: int
    gst_rate_percent: Decimal
    gst_amount_paise: int
    amount_paise: int
    is_tax_inclusive: bool
    currency: str
    provider: PaymentProvider
    provider_order_id: str
    payment_session_id: str
    upi_uri: str
    payment_url: str
    status: PaymentStatus
    order_id: UUID | None
    expires_at: datetime
    created_at: datetime
    paid_at: datetime | None = None
    transaction_reference_number: str | None = None


def verify_request_hash(existing_hash: str, incoming_hash: str) -> None:
    """Verify that an idempotency key is being reused with the same request."""
    if not hmac.compare_digest(existing_hash, incoming_hash):
        raise IdempotencyMismatchError(
            "Idempotency key was reused with a different request payload."
        )


__all__ = [
    "ACTIVE_HOLD_STATUSES",
    "ALLOWED_PAYMENT_STATUS_TRANSITIONS",
    "HOLD_TTL_MINUTES",
    "TERMINAL_PAYMENT_STATUSES",
    "GstBreakdown",
    "PaymentIntentEntity",
    "PaymentProvider",
    "PaymentStatus",
    "calculate_gst_breakdown",
    "compute_hold_expiry",
    "normalize_gst_rate_to_bps",
    "parse_payment_status",
    "round_half_up_ratio",
    "rupees_to_paise_exact",
    "validate_payment_status_transition",
    "verify_request_hash",
]
