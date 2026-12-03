"""Centralized domain exceptions and DRF exception handler for SkipTray V2."""

from rest_framework.response import Response
from rest_framework.views import exception_handler


class SkipTrayException(Exception):
    status_code: int = 400
    code: str = "BAD_REQUEST"

    def __init__(self, message: str, *, code: str | None = None, status_code: int | None = None, extra: dict | None = None):
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        if status_code is not None:
            self.status_code = status_code
        self.extra = extra or {}


class TenantSuspendedException(SkipTrayException):
    status_code = 403
    code = "TENANT_SUSPENDED"


class UserSuspendedException(SkipTrayException):
    status_code = 403
    code = "USER_SUSPENDED"


class TenantAccessDeniedException(SkipTrayException):
    status_code = 403
    code = "TENANT_ACCESS_DENIED"


class ActiveOrdersExistException(SkipTrayException):
    status_code = 409
    code = "ACTIVE_ORDERS_EXIST"

    def __init__(self, active_count: int):
        super().__init__(
            f"Cannot delete canteen with {active_count} active order(s).",
            extra={"active_count": active_count},
        )


class OrderAlreadyAcceptedException(SkipTrayException):
    status_code = 409
    code = "ORDER_ALREADY_ACCEPTED"


class SlotCapacityExceeded(SkipTrayException):
    status_code = 400
    code = "SLOT_CAPACITY_EXCEEDED"


class InvalidColorFormatException(SkipTrayException):
    status_code = 400
    code = "INVALID_COLOR_FORMAT"


class OTPLockedException(SkipTrayException):
    status_code = 423
    code = "OTP_LOCKED"


class OTPCooldownException(SkipTrayException):
    status_code = 429
    code = "OTP_COOLDOWN"


def custom_exception_handler(exc, context):
    if isinstance(exc, SkipTrayException):
        payload = {"detail": exc.message, "code": exc.code, **exc.extra}
        return Response(payload, status=exc.status_code)
    return exception_handler(exc, context)
