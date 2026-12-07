
class PaymentDomainError(Exception):
    """Base exception for payment domain errors."""

class IdempotencyMismatchError(PaymentDomainError):
    """Raised when an idempotency key is reused with a different request."""

class HoldExpiredError(PaymentDomainError):
    """Raised when a payment hold has expired."""

class InvalidPaymentAmountError(PaymentDomainError):
    """Raised when the payment amount is zero or negative."""