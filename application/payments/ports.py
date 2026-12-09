"""Gateway port contracts and DTOs for payment session and status operations."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class GatewaySessionResult:
    """Normalized checkout session returned by a payment gateway adapter."""

    provider_order_id: str
    payment_session_id: str
    upi_uri: str
    payment_url: str


@dataclass(frozen=True)
class GatewayStatusResult:
    """Normalized order payment status returned by a payment gateway adapter."""

    provider_order_id: str
    raw_status: str
    is_paid: bool
    paid_amount_paise: int | None
    currency: str
    transaction_reference_number: str | None = None


class GatewayAdapterError(Exception):
    """Raised when an upstream gateway fails with HTTP 4xx/5xx, timeout, or invalid data."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        provider: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.provider = provider


@runtime_checkable
class PaymentGatewayPort(Protocol):
    """Port interface implemented by concrete payment gateway adapters."""

    def create_session(
        self,
        *,
        provider_order_id: str,
        amount_paise: int,
        currency: str,
        customer_id: str,
        customer_phone: str,
    ) -> GatewaySessionResult:
        """Create a payment session with the upstream gateway."""
        ...

    def fetch_status(self, *, provider_order_id: str) -> GatewayStatusResult:
        """Fetch the current payment status for a gateway order."""
        ...

    def initiate_refund(
        self,
        *,
        provider_order_id: str,
        refund_id: str,
        amount_paise: int,
        reason: str,
    ) -> str:
        """Initiate a refund and return the gateway refund reference identifier."""
        ...
