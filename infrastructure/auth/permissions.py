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
        if not _has_canteen_role(request, {"CANTEEN_ADMIN"}):
            return False
        kwargs = getattr(view, "kwargs", None) or {}
        target_canteen_id = kwargs.get("canteen_id")
        if target_canteen_id is not None:
            return str(request.user.canteen_id) == str(target_canteen_id)
        return True


class IsStudentOrTeacher(BasePermission):
    """Allows active STUDENT or TEACHER users who completed password setup."""

    message = "Consumer access restricted to STUDENT or TEACHER."

    def has_permission(self, request, view) -> bool:
        user = getattr(request, "user", None)
        if not user or not getattr(user, "is_authenticated", False):
            return False
        if getattr(user, "must_change_password", False):
            return False
        if getattr(user, "role", None) not in {"STUDENT", "TEACHER"}:
            return False
        if getattr(user, "tenant_id", None) is None:
            return False
        tenant = getattr(request, "tenant", None)
        return not (tenant is not None and str(user.tenant_id) != str(tenant.id))
