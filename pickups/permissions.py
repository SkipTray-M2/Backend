from rest_framework.permissions import BasePermission


def user_can_operate_canteen(user, canteen_id, tenant_id=None) -> bool:
    """
    Returns True if `user` is an active UNI_ADMIN within the target tenant,
    or an active CANTEEN_ADMIN / STAFF assigned directly to `canteen_id`.
    """
    if not user or not getattr(user, "is_authenticated", False) or not user.is_active:
        return False

    effective_tenant_id = tenant_id or getattr(user, "tenant_id", None)
    if not effective_tenant_id or str(user.tenant_id) != str(effective_tenant_id):
        return False

    if user.role == "UNI_ADMIN":
        return True

    if user.role in ("CANTEEN_ADMIN", "STAFF"):
        return bool(user.canteen_id) and str(user.canteen_id) == str(canteen_id)

    return False


class IsCanteenCounterOperator(BasePermission):
    message = "You do not have counter operator permissions for this canteen."

    def has_permission(self, request, view) -> bool:
        user = request.user
        if not user or not user.is_authenticated or not user.is_active:
            return False

        request_tenant = getattr(request, "tenant", None)
        if request_tenant and str(user.tenant_id) != str(request_tenant.id):
            return False

        return user.role in ("UNI_ADMIN", "CANTEEN_ADMIN", "STAFF")

    def has_object_permission(self, request, view, obj) -> bool:
        tenant_id = getattr(getattr(request, "tenant", None), "id", None) or obj.tenant_id
        canteen_id = getattr(obj, "canteen_id", None) or getattr(obj, "id", None)
        return user_can_operate_canteen(request.user, canteen_id, tenant_id=tenant_id)


class IsOrderOwner(BasePermission):
    message = "You do not have permission to access this order's pickup token."

    def has_permission(self, request, view) -> bool:
        user = request.user
        if not user or not user.is_authenticated or not user.is_active:
            return False

        request_tenant = getattr(request, "tenant", None)
        if request_tenant and str(user.tenant_id) != str(request_tenant.id):
            return False

        return user.role in ("STUDENT", "TEACHER")

    def has_object_permission(self, request, view, obj) -> bool:
        request_tenant = getattr(request, "tenant", None)
        tenant_id = getattr(request_tenant, "id", None) or request.user.tenant_id
        return (
            str(obj.tenant_id) == str(tenant_id)
            and str(obj.customer_id) == str(request.user.id)
        )