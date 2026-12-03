from rest_framework.permissions import BasePermission
from accounts.models import UserRole


class BaseRolePermission(BasePermission):
    allowed_roles: tuple[str, ...] = ()

    def has_permission(self, request, view) -> bool:
        user = getattr(request, "user", None)
        if not user or not user.is_authenticated:
            return False
        if not user.is_active or user.is_suspended:
            return False
        if getattr(user, "must_change_password", False):
            return False
        return user.role in self.allowed_roles


class IsSuperAdmin(BaseRolePermission):
    allowed_roles = (UserRole.SUPER_ADMIN,)


class IsUniAdmin(BaseRolePermission):
    allowed_roles = (UserRole.UNI_ADMIN,)


class IsCanteenAdmin(BaseRolePermission):
    allowed_roles = (UserRole.CANTEEN_ADMIN,)


class IsCanteenStaff(BaseRolePermission):
    allowed_roles = (UserRole.STAFF,)


class IsCampusCustomer(BaseRolePermission):
    allowed_roles = (UserRole.STUDENT, UserRole.TEACHER)


PASSWORD_SETUP_EXEMPT_PATHS = {
    "/api/v1/accounts/me",
    "/api/v1/accounts/me/",
    "/api/v1/accounts/complete-password-setup",
    "/api/v1/accounts/complete-password-setup/",
}


class PasswordSetupCompletePermission(BasePermission):
    """Blocks restricted API routes with 403 when user.must_change_password is True."""

    message = "Password setup must be completed before accessing this resource."

    def has_permission(self, request, view) -> bool:
        user = getattr(request, "user", None)
        if not user or not user.is_authenticated:
            return True
        if getattr(user, "must_change_password", False):
            return request.path in PASSWORD_SETUP_EXEMPT_PATHS
        return True