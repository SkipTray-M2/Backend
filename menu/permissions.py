from rest_framework.permissions import BasePermission

from accounts.models import UserRole  # pyright: ignore[reportMissingImports]


def _resolve_canteen_from_object(obj):
    if hasattr(obj, "tenant_id") and not hasattr(obj, "canteen"):
        return obj
    if hasattr(obj, "canteen"):
        return obj.canteen
    if hasattr(obj, "item") and hasattr(obj.item, "canteen"):
        return obj.item.canteen
    if hasattr(obj, "group") and hasattr(obj.group, "item"):
        return obj.group.item.canteen
    return None


class _BaseCanteenScopedPermission(BasePermission):
    allowed_roles: tuple[str, ...] = ()
    canteen_scoped_roles: tuple[str, ...] = ()

    def has_permission(self, request, view) -> bool:
        user = getattr(request, "user", None)
        if not user or not user.is_authenticated:
            return False
        if not getattr(user, "is_active", True) or getattr(user, "is_suspended", False):
            return False

        role = getattr(user, "role", None)
        if role not in self.allowed_roles:
            return False

        request_tenant = getattr(request, "tenant", None)
        if request_tenant is not None:
            if user.tenant_id is None or str(user.tenant_id) != str(request_tenant.id):
                return False

        kwargs = getattr(view, "kwargs", None) or {}
        canteen_id = kwargs.get("canteen_id")
        if canteen_id is not None and role in self.canteen_scoped_roles:
            return user.canteen_id is not None and str(user.canteen_id) == str(canteen_id)

        return True

    def has_object_permission(self, request, view, obj) -> bool:
        if not self.has_permission(request, view):
            return False

        canteen = _resolve_canteen_from_object(obj)
        if canteen is None:
            return False

        user = request.user
        if user.tenant_id is None or str(user.tenant_id) != str(canteen.tenant_id):
            return False

        role = getattr(user, "role", None)
        if role == UserRole.UNI_ADMIN:
            return True
        if role in self.canteen_scoped_roles:
            return user.canteen_id is not None and str(user.canteen_id) == str(canteen.id)
        return False


class IsCanteenMenuManager(_BaseCanteenScopedPermission):
    """Allow UNI_ADMIN of the same tenant or CANTEEN_ADMIN assigned to the target canteen."""

    message = "Only a UNI_ADMIN of the same tenant or the assigned CANTEEN_ADMIN can manage this menu."
    allowed_roles = (UserRole.UNI_ADMIN, UserRole.CANTEEN_ADMIN)
    canteen_scoped_roles = (UserRole.CANTEEN_ADMIN,)


class IsCanteenStockOperator(_BaseCanteenScopedPermission):
    """Allow UNI_ADMIN of the same tenant, assigned CANTEEN_ADMIN, or assigned STAFF."""

    message = "Only authorized canteen staff, canteen admin, or university admin can update availability."
    allowed_roles = (UserRole.UNI_ADMIN, UserRole.CANTEEN_ADMIN, UserRole.STAFF)
    canteen_scoped_roles = (UserRole.CANTEEN_ADMIN, UserRole.STAFF)
