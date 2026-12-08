
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from uuid import UUID
import hmac

from domain.payments.exceptions import IdempotencyMismatchError


class PaymentStatus(str, Enum):
    INITIATED = "INITIATED"
    CONFIRMED = "CONFIRMED"
    FAILED = "FAILED"
    EXPIRED = "EXPIRED"
    REFUND_REQUIRED = "REFUND_REQUIRED"


class PaymentProvider(str, Enum):
    ZOHO_PAY = "ZOHO_PAY"


HOLD_TTL_MINUTES = 5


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
    amount_paise: int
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
