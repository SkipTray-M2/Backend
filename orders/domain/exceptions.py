"""Pure domain exceptions for Kitchen & Counter Staff operations."""


class OrderDomainException(Exception):
    """Base exception for order domain errors."""

    status_code: int = 400
    code: str = "DOMAIN_ERROR"

    def __init__(self, message: str, *, code: str | None = None, status_code: int | None = None):
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        if status_code is not None:
            self.status_code = status_code


class InvalidOrderTransitionException(OrderDomainException):
    status_code = 409
    code = "INVALID_TRANSITION"


class InvalidOTPException(OrderDomainException):
    status_code = 422
    code = "INVALID_OTP"


class OTPExpiredException(OrderDomainException):
    status_code = 422
    code = "OTP_EXPIRED"


class OTPLockedException(OrderDomainException):
    status_code = 423
    code = "OTP_LOCKED"


class CanteenScopeException(OrderDomainException):
    status_code = 403
    code = "CANTEEN_ACCESS_DENIED"


class DomainValidationException(OrderDomainException):
    status_code = 400
    code = "VALIDATION_ERROR"
