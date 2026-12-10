
from domain.common.exceptions import DomainException


class PaymentDomainError(Exception):
    """Base exception for payment domain errors."""

class IdempotencyMismatchError(PaymentDomainError):
    """Raised when an idempotency key is reused with a different request."""

class HoldExpiredError(PaymentDomainError):
    """Raised when a payment hold has expired."""

class InvalidPaymentAmountError(PaymentDomainError):
    """Raised when the payment amount is zero or negative."""


class PaymentGatewayError(DomainException):
    """Raised when the payment provider cannot create a checkout session."""

    def __init__(self, message: str = "Payment gateway request failed.") -> None:
        super().__init__(
            message,
            code="PAYMENT_GATEWAY_ERROR",
            http_status=502,
        )