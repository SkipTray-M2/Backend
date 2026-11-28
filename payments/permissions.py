from rest_framework.permissions import BasePermission


class IsOrderOwnerCustomer(BasePermission):
    """Allow access only to the customer who owns the order."""

    message = "You do not have permission to access this order's payment."

    def has_permission(self, request, view) -> bool:
        return bool(request.user and request.user.is_authenticated)

    def has_object_permission(self, request, view, obj) -> bool:
        order = getattr(obj, "order", obj)
        return str(order.user_id) == str(request.user.id)


class IsAuthorizedRefundAdmin(BasePermission):
    """Allow refunds only for a UNI_ADMIN of the same tenant or CANTEEN_ADMIN of the order's canteen."""

    message = "Only a UNI_ADMIN of the same tenant or the assigned CANTEEN_ADMIN can process refunds."

    def has_permission(self, request, view) -> bool:
        if not (request.user and request.user.is_authenticated):
            return False
        return getattr(request.user, "role", None) in {"UNI_ADMIN", "CANTEEN_ADMIN"}

    def has_object_permission(self, request, view, obj) -> bool:
        order = getattr(obj, "order", obj)
        user = request.user
        role = getattr(user, "role", None)

        if str(user.tenant_id) != str(order.tenant_id):
            return False
        if role == "UNI_ADMIN":
            return True
        if role == "CANTEEN_ADMIN":
            return user.canteen_id is not None and str(user.canteen_id) == str(order.canteen_id)
        return False
