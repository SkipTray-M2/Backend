"""DRF permission classes for Super Admin and University Governance Control Planes."""

from __future__ import annotations

from rest_framework.permissions import BasePermission

from domain.accounts.policies import SUPER_ADMIN_ROLE, UNI_ADMIN_ROLE
from domain.common.exceptions import PasswordSetupRequiredException
from infrastructure.persistence.models import PublicTenant


class IsSuperAdmin(BasePermission):
    message = "Platform access restricted to SUPER_ADMIN."

    def has_permission(self, request, view) -> bool:
        user = getattr(request, "user", None)
        return bool(
            user
            and getattr(user, "is_authenticated", False)
            and getattr(user, "role", None) == SUPER_ADMIN_ROLE
        )


class IsCanteenAdmin(BasePermission):
    """Enforce CANTEEN_ADMIN role, active tenant match, and assigned canteen scope."""

    message = "Canteen access restricted to an active CANTEEN_ADMIN for their assigned canteen."

    def has_permission(self, request, view) -> bool:
        user = getattr(request, "user", None)
        tenant = getattr(request, "tenant", None)
        if tenant is None:
            tenant_slug = (request.headers.get("X-Tenant-Slug") or "").strip()
            if tenant_slug:
                tenant = PublicTenant.objects.filter(slug=tenant_slug, is_active=True).first()
        if not user or not getattr(user, "is_authenticated", False):
            return False
        if getattr(user, "must_change_password", False):
            return False
        if getattr(user, "role", None) != "CANTEEN_ADMIN":
            return False
        if tenant is None or getattr(user, "tenant_id", None) is None:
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
