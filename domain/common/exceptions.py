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


class ForbiddenDomainException(DomainException):
    def __init__(self, message: str = "Platform access restricted to SUPER_ADMIN.") -> None:
        super().__init__(message, code="FORBIDDEN", http_status=403)


class TenantSuspendedException(DomainException):
    def __init__(self, message: str = "University tenant is currently suspended.") -> None:
        super().__init__(message, code="TENANT_SUSPENDED", http_status=403)


class UserSuspendedException(DomainException):
    def __init__(self, message: str = "User account is currently suspended.") -> None:
        super().__init__(message, code="USER_SUSPENDED", http_status=403)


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
