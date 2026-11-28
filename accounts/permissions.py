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