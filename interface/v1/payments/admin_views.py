"""Admin ledger read views for tenant payment intents (BE1 asg - 4)."""

from __future__ import annotations

from uuid import UUID

from rest_framework import status
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import BasePermission, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from application.payments.list_intents import (
    DEFAULT_PAGE_SIZE,
    ListTenantPaymentIntentsUseCase,
)
from domain.accounts.policies import CANTEEN_ADMIN_ROLE, UNI_ADMIN_ROLE
from infrastructure.auth.authentication import SupabaseJWTAuthentication
from infrastructure.auth.permissions import (
    HasCompletedPasswordSetup,
    ResolveTenantPermission,
)
from infrastructure.payments.read_repository import DjangoPaymentIntentReadRepository
from interface.v1.exceptions import v1_exception_handler


class IsUniOrCanteenAdmin(BasePermission):
    """Allow UNI_ADMIN or CANTEEN_ADMIN bound to the resolved tenant."""

    message = "Payment ledger access restricted to UNI_ADMIN or CANTEEN_ADMIN."

    def has_permission(self, request, view) -> bool:
        user = getattr(request, "user", None)
        tenant = getattr(request, "tenant", None)
        if not user or not getattr(user, "is_authenticated", False):
            return False
        if getattr(user, "must_change_password", False):
            return False
        if tenant is None or getattr(user, "tenant_id", None) is None:
            return False
        if str(user.tenant_id) != str(tenant.id):
            return False

        role = getattr(user, "role", None)
        if role == UNI_ADMIN_ROLE:
            return True
        if role == CANTEEN_ADMIN_ROLE:
            return getattr(user, "canteen_id", None) is not None
        return False


class TenantPaymentIntentListView(APIView):
    """GET /api/v1/payments/intents — paginated tenant-scoped payment intent ledger."""

    authentication_classes = [SupabaseJWTAuthentication]
    permission_classes = [
        IsAuthenticated,
        ResolveTenantPermission,
        HasCompletedPasswordSetup,
        IsUniOrCanteenAdmin,
    ]

    def get_exception_handler(self):
        return v1_exception_handler

    def dispatch(self, request, *args, **kwargs):
        try:
            return super().dispatch(request, *args, **kwargs)
        except Exception as exc:
            return v1_exception_handler(exc, {"view": self, "request": request})

    def get(self, request) -> Response:
        raw_status = request.query_params.get("status")
        raw_canteen_id = request.query_params.get("canteen_id")
        raw_page = request.query_params.get("page")
        raw_page_size = request.query_params.get("page_size")

        canteen_id: UUID | None = None
        if raw_canteen_id is not None and raw_canteen_id.strip():
            try:
                canteen_id = UUID(raw_canteen_id.strip())
            except ValueError as exc:
                raise ValidationError({"canteen_id": "Invalid UUID."}) from exc

        if getattr(request.user, "role", None) == CANTEEN_ADMIN_ROLE:
            assigned_canteen_id = UUID(str(request.user.canteen_id))
            if canteen_id is not None and canteen_id != assigned_canteen_id:
                raise PermissionDenied(
                    "CANTEEN_ADMIN cannot query another canteen's payment intents."
                )
            canteen_id = assigned_canteen_id

        page = 1
        if raw_page is not None and raw_page.strip():
            try:
                page = int(raw_page.strip())
            except ValueError as exc:
                raise ValidationError({"page": "Must be a positive integer."}) from exc

        page_size = DEFAULT_PAGE_SIZE
        if raw_page_size is not None and raw_page_size.strip():
            try:
                page_size = int(raw_page_size.strip())
            except ValueError as exc:
                raise ValidationError({"page_size": "Must be a positive integer."}) from exc

        use_case = ListTenantPaymentIntentsUseCase(DjangoPaymentIntentReadRepository())
        try:
            result = use_case.execute(
                tenant_id=request.tenant.id,
                status=raw_status,
                canteen_id=canteen_id,
                page=page,
                page_size=page_size,
            )
        except ValueError as exc:
            raise ValidationError({"detail": str(exc)}) from exc

        return Response(result.to_dict(), status=status.HTTP_200_OK)
