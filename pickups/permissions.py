from rest_framework.permissions import BasePermission

from domain.pickups.policies import PickupActor, can_operate_canteen


def user_can_operate_canteen(user, canteen_id, tenant_id=None) -> bool:
    """
    Returns True if `user` is an active UNI_ADMIN within the target tenant,
    or an active CANTEEN_ADMIN / STAFF assigned directly to `canteen_id`.
    """
    if not user:
        return False
    actor = PickupActor(
        id=getattr(user, "id", None),
        role=getattr(user, "role", ""),
        is_authenticated=bool(getattr(user, "is_authenticated", False)),
        is_active=bool(getattr(user, "is_active", False)),
        tenant_id=getattr(user, "tenant_id", None),
        canteen_id=getattr(user, "canteen_id", None),
        suspended_until=getattr(user, "suspended_until", None),
    )
    return can_operate_canteen(actor, canteen_id, tenant_id=tenant_id)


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
            and str(obj.user_id) == str(request.user.id)
        )