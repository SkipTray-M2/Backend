from rest_framework.permissions import BasePermission

from accounts.models import UserRole


class IsKitchenStaffOrCanteenAdmin(BasePermission):
    """Allows active, unsuspended STAFF or CANTEEN_ADMIN assigned to a canteen."""

    allowed_roles = (UserRole.STAFF, UserRole.CANTEEN_ADMIN)

    def has_permission(self, request, view) -> bool:
        user = getattr(request, "user", None)
        if not user or not user.is_authenticated:
            return False
        if not user.is_active or user.is_suspended:
            return False
        if user.role not in self.allowed_roles:
            return False
        return user.canteen_id is not None


class IsCanteenAdminOnly(BasePermission):
    """Allows only active, unsuspended CANTEEN_ADMIN assigned to a canteen."""

    def has_permission(self, request, view) -> bool:
        user = getattr(request, "user", None)
        if not user or not user.is_authenticated:
            return False
        if not user.is_active or user.is_suspended:
            return False
        return user.role == UserRole.CANTEEN_ADMIN and user.canteen_id is not None
