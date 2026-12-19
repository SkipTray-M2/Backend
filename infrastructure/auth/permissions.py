"""DRF permission classes for PRD 5B, PRD 4B, PRD 3B, and PRD 1B (Consumer)."""

from __future__ import annotations

from uuid import UUID

from rest_framework.permissions import BasePermission

from domain.accounts.policies import (
    CANTEEN_ADMIN_ROLE,
    CONSUMER_ROLES,
    STAFF_ROLE,
    SUPER_ADMIN_ROLE,
    UNI_ADMIN_ROLE,
)
from domain.common.exceptions import (
    PasswordSetupRequiredException,
    TenantAccessDeniedException,
    TenantSuspendedException,
)
from infrastructure.persistence.models import PublicCanteen, PublicTenant


class IsSuperAdmin(BasePermission):
    message = "Platform access restricted to SUPER_ADMIN."

    def has_permission(self, request, view) -> bool:
        user = getattr(request, "user", None)
        return bool(
            user
            and getattr(user, "is_authenticated", False)
            and getattr(user, "role", None) == SUPER_ADMIN_ROLE
            and not getattr(user, "must_change_password", False)
        )


class IsCanteenAdmin(BasePermission):
    """Enforce CANTEEN_ADMIN role, active tenant match, and assigned canteen scope."""

    message = "Canteen access restricted to an active CANTEEN_ADMIN for their assigned canteen."

    def has_permission(self, request, view) -> bool:
        user = getattr(request, "user", None)
        if not user or not getattr(user, "is_authenticated", False):
            return False
        if getattr(user, "must_change_password", False):
            return False
        if getattr(user, "role", None) != CANTEEN_ADMIN_ROLE:
            return False
        if getattr(user, "tenant_id", None) is None:
            return False
        tenant = getattr(request, "tenant", None)
        if tenant is None:
            tenant = PublicTenant.objects.filter(id=user.tenant_id, is_active=True).first()
        if tenant is None:
            return False
        if str(user.tenant_id) != str(tenant.id):
            return False
        if getattr(user, "canteen_id", None) is None:
            return False

        target_canteen_id = view.kwargs.get("canteen_id") if hasattr(view, "kwargs") else None
        if target_canteen_id is not None and str(user.canteen_id) != str(target_canteen_id):
            return False
        return True


class IsUniAdmin(BasePermission):
    """Allows only authenticated UNI_ADMIN users bound to the resolved tenant."""

    message = "University governance access restricted to UNI_ADMIN."

    def has_permission(self, request, view) -> bool:
        user = getattr(request, "user", None)
        if not user or not getattr(user, "is_authenticated", False):
            return False
        if getattr(user, "role", None) != UNI_ADMIN_ROLE:
            return False
        return getattr(user, "tenant_id", None) is not None


class MustChangePasswordCompleted(BasePermission):
    """Blocks governance routes until first-login password setup is completed."""

    def has_permission(self, request, view) -> bool:
        user = getattr(request, "user", None)
        if user and getattr(user, "must_change_password", False):
            raise PasswordSetupRequiredException()
        return True


class ResolveTenantPermission(BasePermission):
    """Binds request scope from the authenticated user's profile."""

    message = "Valid active university tenant context is required."

    def has_permission(self, request, view) -> bool:
        user = getattr(request, "user", None)
        if not user or not getattr(user, "is_authenticated", False):
            return False

        tenant_id = getattr(user, "tenant_id", None)
        if tenant_id is None:
            if getattr(user, "role", None) != SUPER_ADMIN_ROLE:
                return False
            request.tenant = None
            request.canteen = None
            return True

        tenant = PublicTenant.objects.filter(id=tenant_id).first()
        if tenant is None:
            return False
        if not tenant.is_active:
            raise TenantSuspendedException()

        header_tid = request.headers.get("X-Tenant-ID")
        if header_tid:
            try:
                if UUID(header_tid.strip()) != tenant.id:
                    raise TenantAccessDeniedException()
            except ValueError as exc:
                raise TenantAccessDeniedException() from exc

        if getattr(user, "role", None) != SUPER_ADMIN_ROLE:
            header_slug = request.headers.get("X-Tenant-Slug")
            if header_slug and header_slug.strip().lower() != tenant.slug:
                raise TenantAccessDeniedException()

            query_slugs = request.GET.getlist("tenant")
            if any(slug.strip().lower() != tenant.slug for slug in query_slugs):
                raise TenantAccessDeniedException()

        canteen = None
        if getattr(user, "role", None) in {CANTEEN_ADMIN_ROLE, STAFF_ROLE}:
            canteen_id = getattr(user, "canteen_id", None)
            if canteen_id is None:
                return False
            canteen = PublicCanteen.objects.filter(id=canteen_id, tenant_id=tenant.id).first()
            if canteen is None:
                return False

        request.tenant = tenant
        request.canteen = canteen
        return True


class HasCompletedPasswordSetup(BasePermission):
    message = "Password setup must be completed before accessing this resource."

    def has_permission(self, request, view) -> bool:
        user = getattr(request, "user", None)
        return bool(
            user
            and getattr(user, "is_authenticated", False)
            and not getattr(user, "must_change_password", False)
        )


class IsStudentOrTeacher(BasePermission):
    message = "Consumer access restricted to STUDENT or TEACHER."

    def has_permission(self, request, view) -> bool:
        user = getattr(request, "user", None)
        return bool(
            user
            and getattr(user, "is_authenticated", False)
            and getattr(user, "role", None) in CONSUMER_ROLES
        )


def _has_canteen_role(request, view, allowed_roles: set[str]) -> bool:
    user = getattr(request, "user", None)
    if not user or not getattr(user, "is_authenticated", False):
        return False
    if getattr(user, "must_change_password", False):
        return False
    if getattr(user, "role", None) not in allowed_roles:
        return False
    if (
        getattr(user, "tenant_id", None) is None
        or getattr(user, "canteen_id", None) is None
    ):
        return False
    tenant = getattr(request, "tenant", None)
    if tenant is not None and str(user.tenant_id) != str(tenant.id):
        return False
    target_canteen_id = view.kwargs.get("canteen_id") if hasattr(view, "kwargs") else None
    if target_canteen_id is not None and str(user.canteen_id) != str(target_canteen_id):
        return False
    return True


class IsStaff(BasePermission):
    """Allows active STAFF users bound to a tenant and canteen who completed password setup."""

    message = "Canteen staff access restricted to STAFF."

    def has_permission(self, request, view) -> bool:
        return _has_canteen_role(request, view, {STAFF_ROLE})


class IsCanteenStaffOrAdmin(BasePermission):
    """Allows active STAFF or CANTEEN_ADMIN users who completed password setup."""

    message = "Canteen access restricted to STAFF or CANTEEN_ADMIN."

    def has_permission(self, request, view) -> bool:
        return _has_canteen_role(request, view, {STAFF_ROLE, CANTEEN_ADMIN_ROLE})
