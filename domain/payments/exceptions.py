from domain.common.exceptions import ConflictDomainException


class PaymentDomainError(Exception):
    """Base exception for payment domain errors."""


class IdempotencyMismatchError(PaymentDomainError):
    """Raised when an idempotency key is reused with a different request."""


class HoldExpiredError(PaymentDomainError):
    """Raised when a payment hold has expired."""


class InvalidPaymentAmountError(PaymentDomainError):
    """Raised when the payment amount is zero or negative."""


class InvalidPaymentTransitionError(ConflictDomainException, PaymentDomainError):
    """Raised when a payment intent attempts an invalid lifecycle transition."""

    def __init__(self, message: str = "Invalid payment status transition.") -> None:
        super().__init__(message, code="INVALID_STATUS_TRANSITION")
