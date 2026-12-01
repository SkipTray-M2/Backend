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
