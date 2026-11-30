from django.utils import timezone
from rest_framework.permissions import BasePermission


CUSTOMER_ROLES = ("STUDENT", "TEACHER")
CANTEEN_SCOPED_ROLES = ("STAFF", "CANTEEN_ADMIN")
OPERATOR_ROLES = ("STAFF", "CANTEEN_ADMIN", "UNI_ADMIN")


def _matches_request_tenant(request, user) -> bool:
    """Ensure request.tenant (when set by TenantMiddleware) matches the user's tenant."""
    request_tenant = getattr(request, "tenant", None)
    if request_tenant is None:
        return True
    user_tenant_id = getattr(user, "tenant_id", None)
    return user_tenant_id is not None and str(user_tenant_id) == str(request_tenant.id)


class IsCampusCustomer(BasePermission):
    """Allows active, non-suspended STUDENT or TEACHER accounts within the active tenant."""

    message = "You must be an active, non-suspended campus customer to perform this action."

    def has_permission(self, request, view):
        user = getattr(request, "user", None)
        if not user or not user.is_authenticated or not getattr(user, "is_active", False):
            return False
        if getattr(user, "role", None) not in CUSTOMER_ROLES:
            return False
        if not _matches_request_tenant(request, user):
            return False

        suspended_until = getattr(user, "suspended_until", None)
        if suspended_until and suspended_until > timezone.now():
            self.message = (
                f"Account is suspended until {suspended_until.isoformat()} due to no-show strikes."
            )
            return False

        return True


class IsCanteenOrderOperator(BasePermission):
    """Allows STAFF, CANTEEN_ADMIN, or UNI_ADMIN scoped to their tenant and canteen."""

    message = "You do not have canteen operator permissions for this tenant or canteen."

    def has_permission(self, request, view):
        user = getattr(request, "user", None)
        if not user or not user.is_authenticated or not getattr(user, "is_active", False):
            return False
        role = getattr(user, "role", None)
        if role not in OPERATOR_ROLES:
            return False
        if getattr(user, "tenant_id", None) is None:
            return False
        if not _matches_request_tenant(request, user):
            return False

        canteen_id = view.kwargs.get("canteen_id")
        if canteen_id is not None and role in CANTEEN_SCOPED_ROLES:
            user_canteen_id = getattr(user, "canteen_id", None)
            if user_canteen_id is None or str(user_canteen_id) != str(canteen_id):
                return False

        return True

    def has_object_permission(self, request, view, obj):
        user = getattr(request, "user", None)
        if not self.has_permission(request, view):
            return False

        obj_tenant_id = getattr(obj, "tenant_id", None)
        if obj_tenant_id is None or str(obj_tenant_id) != str(user.tenant_id):
            return False

        if user.role in CANTEEN_SCOPED_ROLES:
            obj_canteen_id = getattr(obj, "canteen_id", None) or getattr(obj, "id", None)
            user_canteen_id = getattr(user, "canteen_id", None)
            if user_canteen_id is None or obj_canteen_id is None:
                return False
            if str(obj_canteen_id) != str(user_canteen_id):
                return False

        return True
