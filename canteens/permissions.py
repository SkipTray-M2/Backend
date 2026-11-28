from django.utils import timezone
from rest_framework.permissions import BasePermission
from accounts.models import UserRole


def _is_active_unsuspended_user(user) -> bool:
    """Return True if the user is authenticated, active, and not currently suspended."""
    if not user or not user.is_authenticated or not user.is_active:
        return False
    suspended_until = getattr(user, "suspended_until", None)
    if suspended_until and suspended_until > timezone.now():
        return False
    return True


def _matches_request_tenant(request, user) -> bool:
    """Reject requests whose resolved request.tenant differs from user.tenant_id."""
    request_tenant = getattr(request, "tenant", None)
    if request_tenant is not None and str(request_tenant.id) != str(user.tenant_id):
        return False
    return True


class IsSuperAdmin(BasePermission):
    """Allows access only to active, unsuspended SUPER_ADMIN users."""

    def has_permission(self, request, view) -> bool:
        user = getattr(request, "user", None)
        return _is_active_unsuspended_user(user) and user.role == UserRole.SUPER_ADMIN


class IsUniAdmin(BasePermission):
    """Allows access only to active, unsuspended UNI_ADMIN users bound to a tenant."""

    def has_permission(self, request, view) -> bool:
        user = getattr(request, "user", None)
        if not _is_active_unsuspended_user(user):
            return False
        if user.role != UserRole.UNI_ADMIN or user.tenant_id is None:
            return False
        return _matches_request_tenant(request, user)


class IsCanteenAdminOrUniAdmin(BasePermission):
    """
    Allows access to active, unsuspended UNI_ADMIN users (tenant-scoped)
    or CANTEEN_ADMIN users (tenant- and canteen-scoped).
    """

    def has_permission(self, request, view) -> bool:
        user = getattr(request, "user", None)
        if not _is_active_unsuspended_user(user) or user.tenant_id is None:
            return False
        if not _matches_request_tenant(request, user):
            return False
        if user.role == UserRole.UNI_ADMIN:
            return True
        if user.role == UserRole.CANTEEN_ADMIN:
            return user.canteen_id is not None
        return False

    def has_object_permission(self, request, view, obj) -> bool:
        user = getattr(request, "user", None)
        if not self.has_permission(request, view):
            return False
        if str(obj.tenant_id) != str(user.tenant_id):
            return False
        if user.role == UserRole.UNI_ADMIN:
            return True
        return str(user.canteen_id) == str(obj.id)
