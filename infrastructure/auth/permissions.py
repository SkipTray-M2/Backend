"""DRF permission classes for Super Admin Control Plane."""

from __future__ import annotations

from rest_framework.permissions import BasePermission

from domain.accounts.policies import SUPER_ADMIN_ROLE


class IsSuperAdmin(BasePermission):
    message = "Platform access restricted to SUPER_ADMIN."

    def has_permission(self, request, view) -> bool:
        user = getattr(request, "user", None)
        return bool(
            user
            and getattr(user, "is_authenticated", False)
            and getattr(user, "role", None) == SUPER_ADMIN_ROLE
        )


def _has_canteen_role(request, allowed_roles: set[str]) -> bool:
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
    return not (tenant is not None and str(user.tenant_id) != str(tenant.id))


class IsCanteenStaffOrAdmin(BasePermission):
    """Allows active STAFF or CANTEEN_ADMIN users who completed password setup."""

    message = "Canteen access restricted to STAFF or CANTEEN_ADMIN."

    def has_permission(self, request, view) -> bool:
        return _has_canteen_role(request, {"STAFF", "CANTEEN_ADMIN"})


class IsCanteenAdmin(BasePermission):
    """Allows active CANTEEN_ADMIN users who completed password setup."""

    message = "Action restricted to CANTEEN_ADMIN."

    def has_permission(self, request, view) -> bool:
        return _has_canteen_role(request, {"CANTEEN_ADMIN"})
