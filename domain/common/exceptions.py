"""Domain exceptions mapped to consistent HTTP error responses in the interface layer."""

from __future__ import annotations

from typing import Any


class DomainException(Exception):
    """Base exception for all business-rule and invariant violations."""

    def __init__(
        self,
        message: str,
        *,
        code: str,
        http_status: int,
        extra: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.http_status = http_status
        self.extra = extra or {}


class ValidationDomainException(DomainException):
    def __init__(self, message: str, *, code: str = "VALIDATION_ERROR", extra: dict[str, Any] | None = None) -> None:
        super().__init__(message, code=code, http_status=400, extra=extra)


class InvalidColorFormatException(ValidationDomainException):
    def __init__(self, message: str = "Primary color must be a 6-digit hex code (e.g., #4F46E5).") -> None:
        super().__init__(message, code="INVALID_PRIMARY_COLOR")


class UnauthorizedDomainException(DomainException):
    def __init__(self, message: str = "Authentication credentials were not provided or are invalid.") -> None:
        super().__init__(message, code="UNAUTHORIZED", http_status=401)


class GuestExpiredException(DomainException):
    def __init__(self, message: str = "Guest account access has expired.") -> None:
        super().__init__(message, code="GUEST_EXPIRED", http_status=401)


class ForbiddenDomainException(DomainException):
    def __init__(self, message: str = "Platform access restricted to SUPER_ADMIN.") -> None:
        super().__init__(message, code="FORBIDDEN", http_status=403)


class TenantSuspendedException(DomainException):
    def __init__(self, message: str = "University tenant is currently suspended.") -> None:
        super().__init__(message, code="TENANT_SUSPENDED", http_status=403)


class UserSuspendedException(DomainException):
    def __init__(
        self,
        message: str = "User account is currently suspended.",
        *,
        strike_count: int | None = None,
        suspended_until: Any = None,
    ) -> None:
        extra: dict[str, Any] = {}
        if strike_count is not None:
            extra["strike_count"] = strike_count
        if suspended_until is not None:
            extra["suspended_until"] = (
                suspended_until.isoformat()
                if hasattr(suspended_until, "isoformat")
                else str(suspended_until)
            )
        super().__init__(message, code="USER_SUSPENDED", http_status=403, extra=extra)


class TenantAccessDeniedException(DomainException):
    def __init__(self, message: str = "Actor does not belong to the resolved university tenant.") -> None:
        super().__init__(message, code="TENANT_ACCESS_DENIED", http_status=403)


class PasswordSetupRequiredException(DomainException):
    def __init__(self, message: str = "Password rotation is required before accessing governance endpoints.") -> None:
        super().__init__(message, code="PASSWORD_SETUP_REQUIRED", http_status=403)


class NotFoundDomainException(DomainException):
    def __init__(self, message: str = "Requested resource was not found.", *, code: str = "NOT_FOUND") -> None:
        super().__init__(message, code=code, http_status=404)


class SlugExistsException(DomainException):
    def __init__(self, slug: str) -> None:
        super().__init__(
            f"A tenant with slug '{slug}' already exists.",
            code="SLUG_EXISTS",
            http_status=409,
        )


class EmailExistsException(DomainException):
    def __init__(self, email: str) -> None:
        super().__init__(
            f"An account with email '{email}' already exists.",
            code="EMAIL_EXISTS",
            http_status=409,
        )


class ActiveOrdersExistException(DomainException):
    def __init__(self, active_count: int, *, resource: str = "tenant") -> None:
        super().__init__(
            f"Cannot delete {resource} while {active_count} active order(s) remain in progress.",
            code="ACTIVE_ORDERS_EXIST",
            http_status=409,
            extra={"active_count": active_count},
        )


class UpstreamAuthException(DomainException):
    def __init__(self, message: str = "Failed to communicate with identity provider.") -> None:
        super().__init__(message, code="SUPABASE_AUTH_ERROR", http_status=502)


class ConflictDomainException(DomainException):
    def __init__(
        self,
        message: str,
        *,
        code: str = "CONFLICT",
        extra: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, code=code, http_status=409, extra=extra)


class ServiceClosedException(DomainException):
    def __init__(self, message: str = "Canteen lunch pre-order service is currently closed.") -> None:
        super().__init__(message, code="SERVICE_CLOSED", http_status=409)


class SundayClosedException(DomainException):
    def __init__(self, message: str = "Canteen is closed on Sundays.") -> None:
        super().__init__(message, code="SUNDAY_CLOSED", http_status=409)


class SlotValidationException(DomainException):
    def __init__(
        self,
        message: str,
        *,
        code: str,
        http_status: int = 400,
        next_feasible_slot: str | None = None,
    ) -> None:
        extra: dict[str, Any] = {}
        if next_feasible_slot is not None:
            extra["next_feasible_slot"] = next_feasible_slot
        super().__init__(message, code=code, http_status=http_status, extra=extra)


class InsufficientStockException(DomainException):
    def __init__(self, message: str = "Insufficient inventory stock for requested operation.") -> None:
        super().__init__(message, code="INSUFFICIENT_STOCK", http_status=400)


class ItemSoldOutException(DomainException):
    def __init__(self, item_name: str | None = None) -> None:
        msg = f"Menu item '{item_name}' is currently sold out." if item_name else "One or more menu items are sold out."
        super().__init__(msg, code="ITEM_SOLD_OUT", http_status=409)


class OrderAlreadyAcceptedException(DomainException):
    def __init__(self, status: str | None = None) -> None:
        msg = (
            f"Order cannot be cancelled because it is already in '{status}' status."
            if status
            else "Order has already been accepted and cannot be cancelled."
        )
        super().__init__(msg, code="ORDER_ALREADY_ACCEPTED", http_status=409)


class InvalidOrderTransitionException(DomainException):
    def __init__(self, current_status: str, target_status: str) -> None:
        super().__init__(
            f"Cannot transition order from '{current_status}' to '{target_status}'.",
            code="INVALID_ORDER_STATUS",
            http_status=409,
        )


class OtpLockedException(DomainException):
    def __init__(self, message: str = "OTP verification is locked due to too many failed attempts.") -> None:
        super().__init__(message, code="OTP_LOCKED", http_status=423)


class OtpCooldownException(DomainException):
    def __init__(self, resend_available_at: Any = None) -> None:
        extra: dict[str, Any] = {}
        if resend_available_at is not None:
            extra["resend_available_at"] = (
                resend_available_at.isoformat()
                if hasattr(resend_available_at, "isoformat")
                else str(resend_available_at)
            )
        super().__init__(
            "Please wait before requesting a new collection OTP.",
            code="OTP_COOLDOWN",
            http_status=429,
            extra=extra,
        )


class ReviewAlreadyAnsweredException(DomainException):
    def __init__(self) -> None:
        super().__init__(
            "This review has already been answered.",
            code="ALREADY_ANSWERED",
            http_status=409,
        )


class DuplicateReviewException(DomainException):
    def __init__(self) -> None:
        super().__init__(
            "A review has already been submitted for this order item.",
            code="DUPLICATE_REVIEW",
            http_status=409,
        )
