"""DRF permission classes for Super Admin and University Governance Control Planes."""

from __future__ import annotations

from rest_framework.permissions import BasePermission

from domain.accounts.policies import SUPER_ADMIN_ROLE, UNI_ADMIN_ROLE
from domain.common.exceptions import PasswordSetupRequiredException


class IsSuperAdmin(BasePermission):
    message = "Platform access restricted to SUPER_ADMIN."

    def has_permission(self, request, view) -> bool:
        user = getattr(request, "user", None)
        return bool(
            user
            and getattr(user, "is_authenticated", False)
            and getattr(user, "role", None) == SUPER_ADMIN_ROLE
        )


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
