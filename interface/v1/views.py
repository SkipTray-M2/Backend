"""DRF APIViews for PRD 5B Super Admin Control Plane (/api/v1/)."""

from __future__ import annotations

from datetime import date
from uuid import UUID

from django.conf import settings
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from application.accounts.use_cases import (
    ProvisionCanteenStaffCommand,
    ProvisionTenantAdminCommand,
)
from application.orders.consumer_use_cases import OrderItemInput, PlaceOrderCommand
from application.tenants.use_cases import (
    CreateTenantCommand,
    DeleteTenantCommand,
    ToggleTenantStatusCommand,
    UpdateTenantCommand,
    UpdateTenantSettingsCommand,
)
from domain.accounts.policies import (
    CANTEEN_ADMIN_ROLE,
    CONSUMER_ROLES,
    STAFF_ROLE,
    UNI_ADMIN_ROLE,
)
from domain.common.exceptions import ForbiddenDomainException, ValidationDomainException
from infrastructure.auth.authentication import SupabaseJWTAuthentication
from infrastructure.auth.permissions import (
    HasCompletedPasswordSetup,
    IsCanteenAdmin,
    IsCanteenStaffOrAdmin,
    IsStudentOrTeacher,
    IsSuperAdmin,
    ResolveTenantPermission,
)
from interface.api.v1.uni_admin.serializers import MeSerializer
from interface.v1.container import build_use_cases
from interface.v1.exceptions import v1_exception_handler
from interface.v1.serializers import (
    CancelOrderSerializer,
    CanteenTaxConfigSerializer,
    CreateFavoriteSerializer,
    CreateTenantSerializer,
    DailyFoodSerializer,
    InvProductSerializer,
    LunchSlotConfigSerializer,
    MenuItemSerializer,
    PlaceOrderSerializer,
    ProvisionStaffSerializer,
    ProvisionUniAdminSerializer,
    RegisterDeviceSerializer,
    ReorderExecuteSerializer,
    ReorderPreviewSerializer,
    ReviewReplySerializer,
    StockMovementSerializer,
    SubmitReviewsSerializer,
    SuperAdminCreateTenantSerializer,
    SuperAdminProvisionUniAdminSerializer,
    SuperAdminUpdateTenantSerializer,
    ToggleTenantStatusSerializer,
    UpdateTenantSettingsSerializer,
)


def _client_ip(request) -> str | None:
    num_proxies = settings.REST_FRAMEWORK.get("NUM_PROXIES", 0)
    if num_proxies > 0:
        forwarded = request.META.get("HTTP_X_FORWARDED_FOR")
        if forwarded:
            parts = [p.strip() for p in forwarded.split(",") if p.strip()]
            if parts:
                return parts[-min(num_proxies, len(parts))]
    return request.META.get("REMOTE_ADDR")


def _parse_uuid(raw: UUID | str, field_name: str) -> UUID:
    if isinstance(raw, UUID):
        return raw
    try:
        return UUID(str(raw).strip())
    except ValueError as exc:
        raise ValidationDomainException(f"Invalid UUID for '{field_name}'.", code="INVALID_UUID") from exc


def _parse_optional_uuid(raw: str | None, field_name: str) -> UUID | None:
    if not raw or not raw.strip():
        return None
    return _parse_uuid(raw, field_name)


def _assert_actor_canteen_query_scope(request, message: str) -> None:
    """Reject explicit ?canteen_id= query overrides targeting another canteen."""
    requested_canteen_id = _parse_optional_uuid(request.GET.get("canteen_id"), "canteen_id")
    if requested_canteen_id is None:
        return
    role = getattr(request.user, "role", None)
    if role in {CANTEEN_ADMIN_ROLE, STAFF_ROLE}:
        actor_canteen_id = getattr(request.user, "canteen_id", None)
        if actor_canteen_id is None or str(actor_canteen_id) != str(requested_canteen_id):
            raise ForbiddenDomainException(message)


def _parse_optional_bool(raw: str | None, field_name: str) -> bool | None:
    if raw is None or not raw.strip():
        return None
    lowered = raw.strip().lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    raise ValidationDomainException(f"Invalid boolean for '{field_name}'.", code="INVALID_BOOLEAN")


def _parse_int(raw: str | None, default: int, field_name: str) -> int:
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError as exc:
        raise ValidationDomainException(f"Invalid integer for '{field_name}'.", code="INVALID_INTEGER") from exc


def _parse_optional_date(raw: str | None, field_name: str) -> date | None:
    if raw is None or not raw.strip():
        return None
    try:
        return date.fromisoformat(raw.strip())
    except ValueError as exc:
        raise ValidationDomainException(f"Invalid ISO date for '{field_name}'.", code="INVALID_DATE") from exc


class _BaseV1APIView(APIView):
    """Shared authentication and { error, code } exception handling for /api/v1/."""

    authentication_classes = [SupabaseJWTAuthentication]

    def get_exception_handler(self):
        return v1_exception_handler

    def dispatch(self, request, *args, **kwargs):
        try:
            return super().dispatch(request, *args, **kwargs)
        except Exception as exc:
            return v1_exception_handler(exc, {"view": self, "request": request})


class BaseSuperAdminAPIView(_BaseV1APIView):
    """Base view enforcing IsSuperAdmin and completed password setup."""

    permission_classes = [IsSuperAdmin, HasCompletedPasswordSetup]


class BaseConsumerAPIView(_BaseV1APIView):
    """Base view enforcing tenant resolution, password setup, and STUDENT/TEACHER role."""

    permission_classes = [ResolveTenantPermission, HasCompletedPasswordSetup, IsStudentOrTeacher]


class BaseCanteenAdminAPIView(_BaseV1APIView):
    """Base view enforcing tenant resolution, password setup, and CANTEEN_ADMIN role + canteen scope."""

    permission_classes = [ResolveTenantPermission, HasCompletedPasswordSetup, IsCanteenAdmin]


class BaseCanteenStaffOrAdminAPIView(_BaseV1APIView):
    """Base view enforcing tenant resolution, password setup, and STAFF/CANTEEN_ADMIN + canteen scope."""

    permission_classes = [ResolveTenantPermission, HasCompletedPasswordSetup, IsCanteenStaffOrAdmin]


class SuperAdminMeView(BaseSuperAdminAPIView):
    def get(self, request):
        return Response(MeSerializer(request.user).data, status=status.HTTP_200_OK)


def _actor_must_change_password(request) -> bool:
    return bool(getattr(request.user, "must_change_password", False))


def _list_tenants_response(request, *, query: str | None) -> Response:
    uc = build_use_cases()["list_tenants"]
    data = uc.execute(
        actor_role=request.user.role,
        query=query,
        is_active=_parse_optional_bool(request.GET.get("is_active"), "is_active"),
        page=_parse_int(request.GET.get("page"), 1, "page"),
        page_size=_parse_int(request.GET.get("page_size"), 20, "page_size"),
        actor_must_change_password=_actor_must_change_password(request),
    )
    return Response(data, status=status.HTTP_200_OK)


def _create_tenant_response(request, serializer_cls) -> Response:
    serializer = serializer_cls(data=request.data)
    serializer.is_valid(raise_exception=True)
    uc = build_use_cases()["create_tenant"]
    created = uc.execute(
        CreateTenantCommand(
            actor_id=request.user.id,
            actor_role=request.user.role,
            ip_address=_client_ip(request),
            actor_must_change_password=_actor_must_change_password(request),
            **serializer.validated_data,
        )
    )
    return Response(created, status=status.HTTP_201_CREATED)


class PlatformMetricsView(BaseSuperAdminAPIView):
    def get(self, request):
        uc = build_use_cases()["get_platform_metrics"]
        data = uc.execute(
            actor_role=request.user.role,
            actor_must_change_password=_actor_must_change_password(request),
        )
        return Response(data, status=status.HTTP_200_OK)


class SuperAdminOverviewView(BaseSuperAdminAPIView):
    def get(self, request):
        uc = build_use_cases()["get_platform_overview"]
        data = uc.execute(
            actor_role=request.user.role,
            actor_must_change_password=_actor_must_change_password(request),
        )
        return Response(data, status=status.HTTP_200_OK)


class TenantListCreateView(BaseSuperAdminAPIView):
    def get(self, request):
        return _list_tenants_response(request, query=request.GET.get("q"))

    def post(self, request):
        return _create_tenant_response(request, CreateTenantSerializer)


class SuperAdminTenantsView(BaseSuperAdminAPIView):
    def get(self, request):
        return _list_tenants_response(
            request,
            query=request.GET.get("q") or request.GET.get("search"),
        )

    def post(self, request):
        return _create_tenant_response(request, SuperAdminCreateTenantSerializer)


class SuperAdminTenantDetailView(BaseSuperAdminAPIView):
    def get(self, request, tenant_id: str):
        uc = build_use_cases()["get_tenant_detail"]
        tenant = uc.execute(
            actor_role=request.user.role,
            tenant_id=_parse_uuid(tenant_id, "tenant_id"),
            actor_must_change_password=_actor_must_change_password(request),
        )
        return Response(tenant, status=status.HTTP_200_OK)

    def patch(self, request, tenant_id: str):
        serializer = SuperAdminUpdateTenantSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        uc = build_use_cases()["update_tenant"]
        updated = uc.execute(
            UpdateTenantCommand(
                actor_id=request.user.id,
                actor_role=request.user.role,
                ip_address=_client_ip(request),
                tenant_id=_parse_uuid(tenant_id, "tenant_id"),
                actor_must_change_password=_actor_must_change_password(request),
                **serializer.validated_data,
            )
        )
        return Response(updated, status=status.HTTP_200_OK)

    def delete(self, request, tenant_id: str):
        uc = build_use_cases()["delete_tenant_cascade"]
        uc.execute(
            DeleteTenantCommand(
                actor_id=request.user.id,
                actor_role=request.user.role,
                tenant_id=_parse_uuid(tenant_id, "tenant_id"),
                actor_must_change_password=_actor_must_change_password(request),
            )
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class TenantSettingsUpdateView(BaseSuperAdminAPIView):
    def put(self, request, tenant_id: str):
        serializer = UpdateTenantSettingsSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        uc = build_use_cases()["update_tenant_settings"]
        updated = uc.execute(
            UpdateTenantSettingsCommand(
                actor_id=request.user.id,
                actor_role=request.user.role,
                ip_address=_client_ip(request),
                tenant_id=_parse_uuid(tenant_id, "tenant_id"),
                actor_must_change_password=_actor_must_change_password(request),
                **serializer.validated_data,
            )
        )
        return Response(updated, status=status.HTTP_200_OK)


class TenantStatusToggleView(BaseSuperAdminAPIView):
    def patch(self, request, tenant_id: str):
        serializer = ToggleTenantStatusSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        uc = build_use_cases()["toggle_tenant_status"]
        updated = uc.execute(
            ToggleTenantStatusCommand(
                actor_id=request.user.id,
                actor_role=request.user.role,
                ip_address=_client_ip(request),
                tenant_id=_parse_uuid(tenant_id, "tenant_id"),
                is_active=serializer.validated_data["is_active"],
                actor_must_change_password=_actor_must_change_password(request),
            )
        )
        return Response(updated, status=status.HTTP_200_OK)


class TenantDeleteView(BaseSuperAdminAPIView):
    def delete(self, request, tenant_id: str):
        uc = build_use_cases()["delete_tenant_cascade"]
        uc.execute(
            DeleteTenantCommand(
                actor_id=request.user.id,
                actor_role=request.user.role,
                tenant_id=_parse_uuid(tenant_id, "tenant_id"),
                actor_must_change_password=_actor_must_change_password(request),
            )
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class UniAdminListView(BaseSuperAdminAPIView):
    def get(self, request):
        uc = build_use_cases()["list_uni_admins"]
        tenant_id = _parse_optional_uuid(request.GET.get("tenant_id"), "tenant_id")
        data = uc.execute(
            actor_role=request.user.role,
            tenant_id=tenant_id,
            page=_parse_int(request.GET.get("page"), 1, "page"),
            page_size=_parse_int(request.GET.get("page_size"), 25, "page_size"),
            actor_must_change_password=_actor_must_change_password(request),
        )
        return Response(data, status=status.HTTP_200_OK)


class ProvisionUniAdminView(BaseSuperAdminAPIView):
    def post(self, request):
        serializer = ProvisionUniAdminSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        uc = build_use_cases()["provision_uni_admin"]
        created = uc.execute(
            ProvisionTenantAdminCommand(
                actor_id=request.user.id,
                actor_role=request.user.role,
                ip_address=_client_ip(request),
                actor_must_change_password=_actor_must_change_password(request),
                **serializer.validated_data,
            )
        )
        return Response(created, status=status.HTTP_201_CREATED)


class SuperAdminTenantUniAdminsView(BaseSuperAdminAPIView):
    def get(self, request, tenant_id: str):
        uc = build_use_cases()["list_uni_admins"]
        data = uc.execute(
            actor_role=request.user.role,
            tenant_id=_parse_uuid(tenant_id, "tenant_id"),
            page=_parse_int(request.GET.get("page"), 1, "page"),
            page_size=_parse_int(request.GET.get("page_size"), 25, "page_size"),
            actor_must_change_password=_actor_must_change_password(request),
            verify_tenant_exists=True,
        )
        return Response(data, status=status.HTTP_200_OK)

    def post(self, request, tenant_id: str):
        serializer = SuperAdminProvisionUniAdminSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        uc = build_use_cases()["provision_uni_admin"]
        created = uc.execute(
            ProvisionTenantAdminCommand(
                actor_id=request.user.id,
                actor_role=request.user.role,
                ip_address=_client_ip(request),
                tenant_id=_parse_uuid(tenant_id, "tenant_id"),
                actor_must_change_password=_actor_must_change_password(request),
                **serializer.validated_data,
            )
        )
        return Response(created, status=status.HTTP_201_CREATED)


class ProvisioningAuditLogView(BaseSuperAdminAPIView):
    def get(self, request):
        uc = build_use_cases()["list_provisioning_audit"]
        data = uc.execute(
            actor_role=request.user.role,
            tenant_id=_parse_optional_uuid(request.GET.get("tenant_id"), "tenant_id"),
            action=request.GET.get("action"),
            page=_parse_int(request.GET.get("page"), 1, "page"),
            page_size=_parse_int(request.GET.get("page_size"), 25, "page_size"),
            actor_must_change_password=_actor_must_change_password(request),
        )
        return Response(data, status=status.HTTP_200_OK)


class SecurityAuditLogView(BaseSuperAdminAPIView):
    def get(self, request):
        uc = build_use_cases()["list_security_audit"]
        data = uc.execute(
            actor_role=request.user.role,
            tenant_id=_parse_optional_uuid(request.GET.get("tenant_id"), "tenant_id"),
            canteen_id=_parse_optional_uuid(request.GET.get("canteen_id"), "canteen_id"),
            action_type=request.GET.get("action_type"),
            page=_parse_int(request.GET.get("page"), 1, "page"),
            page_size=_parse_int(request.GET.get("page_size"), 25, "page_size"),
            actor_must_change_password=_actor_must_change_password(request),
        )
        return Response(data, status=status.HTTP_200_OK)


class StrikeAuditLogView(BaseSuperAdminAPIView):
    def get(self, request):
        uc = build_use_cases()["list_strike_audit"]
        data = uc.execute(
            actor_role=request.user.role,
            tenant_id=_parse_optional_uuid(request.GET.get("tenant_id"), "tenant_id"),
            student_id=_parse_optional_uuid(request.GET.get("student_id"), "student_id"),
            page=_parse_int(request.GET.get("page"), 1, "page"),
            page_size=_parse_int(request.GET.get("page_size"), 25, "page_size"),
            actor_must_change_password=_actor_must_change_password(request),
        )
        return Response(data, status=status.HTTP_200_OK)


class AuthOrphanAuditLogView(BaseSuperAdminAPIView):
    def get(self, request):
        uc = build_use_cases()["list_auth_orphans"]
        data = uc.execute(
            actor_role=request.user.role,
            tenant_id=_parse_optional_uuid(request.GET.get("tenant_id"), "tenant_id"),
            status=request.GET.get("status"),
            page=_parse_int(request.GET.get("page"), 1, "page"),
            page_size=_parse_int(request.GET.get("page_size"), 25, "page_size"),
            actor_must_change_password=_actor_must_change_password(request),
        )
        return Response(data, status=status.HTTP_200_OK)


class RetryAuthOrphanView(BaseSuperAdminAPIView):
    def post(self, request, orphan_id: str):
        uc = build_use_cases()["retry_auth_orphan"]
        data = uc.execute(
            actor_role=request.user.role,
            orphan_id=_parse_uuid(orphan_id, "orphan_id"),
            actor_must_change_password=_actor_must_change_password(request),
        )
        http_status = (
            status.HTTP_200_OK
            if data.get("status") == "RESOLVED"
            else status.HTTP_502_BAD_GATEWAY
        )
        return Response(data, status=http_status)


# --- PRD 1B (Consumer) Views ---


class CanteenSlotsView(BaseConsumerAPIView):
    def get(self, request, canteen_id: str):
        uc = build_use_cases()["get_canteen_slots"]
        data = uc.execute(
            tenant_id=request.tenant.id,
            canteen_id=_parse_uuid(canteen_id, "canteen_id"),
            prep_minutes=_parse_int(request.GET.get("prep_minutes"), 10, "prep_minutes"),
            target_date=_parse_optional_date(request.GET.get("date"), "date"),
        )
        return Response(data, status=status.HTTP_200_OK)


class CanteenQueueStatusView(BaseConsumerAPIView):
    def get(self, request, canteen_id: str):
        uc = build_use_cases()["get_canteen_queue_status"]
        data = uc.execute(
            tenant_id=request.tenant.id,
            canteen_id=_parse_uuid(canteen_id, "canteen_id"),
        )
        return Response(data, status=status.HTTP_200_OK)


class FavoritesListCreateView(BaseConsumerAPIView):
    def get(self, request):
        uc = build_use_cases()["list_favorites"]
        data = uc.execute(tenant_id=request.tenant.id, user_id=request.user.id)
        return Response({"results": data}, status=status.HTTP_200_OK)

    def post(self, request):
        serializer = CreateFavoriteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        uc = build_use_cases()["add_favorite"]
        created = uc.execute(
            tenant_id=request.tenant.id,
            user_id=request.user.id,
            **serializer.validated_data,
        )
        return Response(created, status=status.HTTP_201_CREATED)

    def delete(self, request):
        raw_id = request.GET.get("id") or (request.data.get("id") if isinstance(request.data, dict) else None)
        fav_id = _parse_uuid(raw_id or "", "id")
        uc = build_use_cases()["delete_favorite"]
        uc.execute(user_id=request.user.id, favorite_id=fav_id)
        return Response(status=status.HTTP_204_NO_CONTENT)


class FavoriteDetailView(BaseConsumerAPIView):
    def delete(self, request, favorite_id: str):
        uc = build_use_cases()["delete_favorite"]
        uc.execute(user_id=request.user.id, favorite_id=_parse_uuid(favorite_id, "favorite_id"))
        return Response(status=status.HTTP_204_NO_CONTENT)


class OrderPlaceView(BaseConsumerAPIView):
    def post(self, request):
        serializer = PlaceOrderSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        v = serializer.validated_data
        uc = build_use_cases()["place_order"]
        created = uc.execute(
            PlaceOrderCommand(
                tenant_id=request.tenant.id,
                user_id=request.user.id,
                canteen_id=v["canteen_id"],
                pickup_time=v["pickup_time"],
                requested_pickup_time=v["requested_pickup_time"] or v["pickup_time"],
                is_takeaway=v["is_takeaway"],
                idempotency_key=v["idempotency_key"],
                items=[
                    OrderItemInput(menu_item_id=it["menu_item_id"], quantity=it["quantity"])
                    for it in v["items"]
                ],
            )
        )
        return Response(created, status=status.HTTP_201_CREATED)


class ReorderPreviewView(BaseConsumerAPIView):
    def post(self, request):
        serializer = ReorderPreviewSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        uc = build_use_cases()["reorder_preview"]
        data = uc.execute(
            tenant_id=request.tenant.id,
            user_id=request.user.id,
            **serializer.validated_data,
        )
        return Response(data, status=status.HTTP_200_OK)


class ReorderExecuteView(BaseConsumerAPIView):
    def post(self, request):
        serializer = ReorderExecuteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        uc = build_use_cases()["reorder_execute"]
        created = uc.execute(
            tenant_id=request.tenant.id,
            user_id=request.user.id,
            **serializer.validated_data,
        )
        return Response(created, status=status.HTTP_201_CREATED)


class ActiveOrdersView(BaseConsumerAPIView):
    def get(self, request):
        uc = build_use_cases()["list_active_orders"]
        data = uc.execute(tenant_id=request.tenant.id, user_id=request.user.id)
        return Response({"results": data}, status=status.HTTP_200_OK)


class OrderHistoryView(BaseConsumerAPIView):
    def get(self, request):
        uc = build_use_cases()["list_order_history"]
        data = uc.execute(tenant_id=request.tenant.id, user_id=request.user.id)
        return Response({"results": data}, status=status.HTTP_200_OK)


class CancelOrderView(BaseConsumerAPIView):
    def post(self, request, order_id: str):
        serializer = CancelOrderSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        uc = build_use_cases()["cancel_order"]
        updated = uc.execute(
            tenant_id=request.tenant.id,
            user_id=request.user.id,
            order_id=_parse_uuid(order_id, "order_id"),
            cancellation_reason=serializer.validated_data.get("cancellation_reason"),
        )
        return Response(updated, status=status.HTTP_200_OK)


class RequestCollectionOTPView(BaseConsumerAPIView):
    throttle_scope = "pickup_verify"

    def post(self, request, order_id: str):
        uc = build_use_cases()["request_collection_otp"]
        data = uc.execute(
            tenant_id=request.tenant.id,
            user_id=request.user.id,
            order_id=_parse_uuid(order_id, "order_id"),
            ip_address=_client_ip(request),
        )
        return Response(data, status=status.HTTP_200_OK)


class RegisterDeviceView(BaseConsumerAPIView):
    def post(self, request):
        serializer = RegisterDeviceSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        uc = build_use_cases()["register_device"]
        data = uc.execute(
            tenant_id=request.tenant.id,
            user_id=request.user.id,
            **serializer.validated_data,
        )
        return Response(data, status=status.HTTP_200_OK)


# --- PRD 3B (Canteen Admin) Views ---


class CanteenMenuItemsView(_BaseV1APIView):
    def get_permissions(self):
        if self.request.method == "GET":
            return [ResolveTenantPermission(), HasCompletedPasswordSetup()]
        return [ResolveTenantPermission(), HasCompletedPasswordSetup(), IsCanteenAdmin()]

    def get(self, request, canteen_id: str):
        parsed_canteen_id = _parse_uuid(canteen_id, "canteen_id")
        role = getattr(request.user, "role", None)
        if role in {CANTEEN_ADMIN_ROLE, STAFF_ROLE}:
            actor_canteen_id = getattr(request.user, "canteen_id", None)
            if actor_canteen_id is None or str(actor_canteen_id) != str(parsed_canteen_id):
                raise ForbiddenDomainException("Cannot access menu items for another canteen.")
        elif role not in (*CONSUMER_ROLES, UNI_ADMIN_ROLE):
            raise ForbiddenDomainException("Access denied.")
        uc = build_use_cases()["list_menu_items"]
        data = uc.execute(
            canteen_id=parsed_canteen_id,
            tenant_id=request.tenant.id,
            available_only=role in CONSUMER_ROLES,
        )
        return Response({"results": data}, status=status.HTTP_200_OK)

    def post(self, request, canteen_id: str):
        serializer = MenuItemSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        uc = build_use_cases()["upsert_menu_item"]
        created = uc.execute(
            tenant_id=request.tenant.id,
            canteen_id=_parse_uuid(canteen_id, "canteen_id"),
            item_id=None,
            payload=serializer.validated_data,
        )
        return Response(created, status=status.HTTP_201_CREATED)


class CanteenMenuItemDetailView(BaseCanteenAdminAPIView):
    def patch(self, request, canteen_id: str, item_id: str):
        serializer = MenuItemSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        uc = build_use_cases()["upsert_menu_item"]
        updated = uc.execute(
            tenant_id=request.tenant.id,
            canteen_id=_parse_uuid(canteen_id, "canteen_id"),
            item_id=_parse_uuid(item_id, "item_id"),
            payload=serializer.validated_data,
            partial=True,
        )
        return Response(updated, status=status.HTTP_200_OK)

    def delete(self, request, canteen_id: str, item_id: str):
        uc = build_use_cases()["delete_menu_item"]
        uc.execute(
            tenant_id=request.tenant.id,
            canteen_id=_parse_uuid(canteen_id, "canteen_id"),
            item_id=_parse_uuid(item_id, "item_id"),
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class CanteenInventoryProductsView(BaseCanteenAdminAPIView):
    def get(self, request, canteen_id: str):
        uc = build_use_cases()["list_inventory_products"]
        data = uc.execute(canteen_id=_parse_uuid(canteen_id, "canteen_id"))
        return Response({"results": data}, status=status.HTTP_200_OK)

    def post(self, request, canteen_id: str):
        serializer = InvProductSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        uc = build_use_cases()["create_inventory_product"]
        created = uc.execute(
            tenant_id=request.tenant.id,
            canteen_id=_parse_uuid(canteen_id, "canteen_id"),
            **serializer.validated_data,
        )
        return Response(created, status=status.HTTP_201_CREATED)


class CanteenInventoryLedgerView(BaseCanteenAdminAPIView):
    def get(self, request, canteen_id: str):
        uc = build_use_cases()["list_inventory_ledger"]
        data = uc.execute(
            canteen_id=_parse_uuid(canteen_id, "canteen_id"),
            product_id=_parse_optional_uuid(request.GET.get("product_id"), "product_id"),
            page=_parse_int(request.GET.get("page"), 1, "page"),
            page_size=_parse_int(request.GET.get("limit") or request.GET.get("page_size"), 25, "limit"),
        )
        return Response(data, status=status.HTTP_200_OK)


class CanteenInventoryMovementsView(BaseCanteenAdminAPIView):
    def post(self, request, canteen_id: str):
        serializer = StockMovementSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        uc = build_use_cases()["record_stock_movement"]
        result = uc.execute(
            tenant_id=request.tenant.id,
            canteen_id=_parse_uuid(canteen_id, "canteen_id"),
            actor_id=request.user.id,
            **serializer.validated_data,
        )
        return Response(result, status=status.HTTP_201_CREATED)


class CanteenInventoryDailyFoodView(BaseCanteenAdminAPIView):
    def post(self, request, canteen_id: str):
        serializer = DailyFoodSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        uc = build_use_cases()["record_daily_food"]
        result = uc.execute(
            tenant_id=request.tenant.id,
            canteen_id=_parse_uuid(canteen_id, "canteen_id"),
            **serializer.validated_data,
        )
        return Response(result, status=status.HTTP_200_OK)


class CanteenScheduleView(BaseCanteenAdminAPIView):
    def get(self, request, canteen_id: str):
        uc = build_use_cases()["get_canteen_schedule"]
        data = uc.execute(canteen_id=_parse_uuid(canteen_id, "canteen_id"))
        return Response(data, status=status.HTTP_200_OK)

    def put(self, request, canteen_id: str):
        return self._update(request, canteen_id, partial=False)

    def patch(self, request, canteen_id: str):
        return self._update(request, canteen_id, partial=True)

    def _update(self, request, canteen_id: str, *, partial: bool):
        serializer = LunchSlotConfigSerializer(data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        uc = build_use_cases()["update_canteen_schedule"]
        updated = uc.execute(
            tenant_id=request.tenant.id,
            canteen_id=_parse_uuid(canteen_id, "canteen_id"),
            payload=serializer.validated_data,
            partial=partial,
        )
        return Response(updated, status=status.HTTP_200_OK)


class CanteenTaxConfigView(BaseCanteenAdminAPIView):
    def get(self, request, canteen_id: str):
        uc = build_use_cases()["get_canteen_tax_config"]
        data = uc.execute(canteen_id=_parse_uuid(canteen_id, "canteen_id"))
        return Response(data, status=status.HTTP_200_OK)

    def put(self, request, canteen_id: str):
        serializer = CanteenTaxConfigSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        uc = build_use_cases()["update_canteen_tax_config"]
        updated = uc.execute(
            tenant_id=request.tenant.id,
            canteen_id=_parse_uuid(canteen_id, "canteen_id"),
            **serializer.validated_data,
        )
        return Response(updated, status=status.HTTP_200_OK)


class CanteenStaffListView(BaseCanteenAdminAPIView):
    def get(self, request):
        _assert_actor_canteen_query_scope(
            request,
            "Cannot access staff for another canteen.",
        )
        uc = build_use_cases()["list_canteen_staff"]
        data = uc.execute(
            tenant_id=request.tenant.id,
            canteen_id=request.user.canteen_id,
        )
        return Response({"results": data}, status=status.HTTP_200_OK)


class ProvisionCanteenStaffView(BaseCanteenAdminAPIView):
    def post(self, request):
        serializer = ProvisionStaffSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        uc = build_use_cases()["provision_canteen_staff"]
        created = uc.execute(
            ProvisionCanteenStaffCommand(
                actor_id=request.user.id,
                tenant_id=request.tenant.id,
                canteen_id=request.user.canteen_id,
                ip_address=_client_ip(request),
                **serializer.validated_data,
            )
        )
        return Response(created, status=status.HTTP_201_CREATED)


class ReviewsView(_BaseV1APIView):
    """GET for CANTEEN_ADMIN (PRD 3B), POST for STUDENT/TEACHER (PRD 1B)."""

    def get_permissions(self):
        if self.request.method == "POST":
            return [ResolveTenantPermission(), HasCompletedPasswordSetup(), IsStudentOrTeacher()]
        return [ResolveTenantPermission(), HasCompletedPasswordSetup(), IsCanteenAdmin()]

    def get(self, request):
        _assert_actor_canteen_query_scope(
            request,
            "Cannot access reviews for another canteen.",
        )
        unanswered_only = _parse_optional_bool(request.GET.get("unanswered_only"), "unanswered_only") or False
        uc = build_use_cases()["list_canteen_reviews"]
        data = uc.execute(canteen_id=request.user.canteen_id, unanswered_only=unanswered_only)
        return Response({"results": data}, status=status.HTTP_200_OK)

    def post(self, request):
        serializer = SubmitReviewsSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        uc = build_use_cases()["submit_reviews"]
        created = uc.execute(
            tenant_id=request.tenant.id,
            user_id=request.user.id,
            **serializer.validated_data,
        )
        return Response({"results": created}, status=status.HTTP_201_CREATED)


class ReviewReplyView(BaseCanteenAdminAPIView):
    def post(self, request, review_id: str):
        serializer = ReviewReplySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        uc = build_use_cases()["reply_to_review"]
        updated = uc.execute(
            tenant_id=request.tenant.id,
            actor_canteen_id=request.user.canteen_id,
            review_id=_parse_uuid(review_id, "review_id"),
            admin_reply=serializer.validated_data["admin_reply"],
        )
        return Response(updated, status=status.HTTP_200_OK)


class MarkOrderNoShowView(BaseCanteenAdminAPIView):
    def post(self, request, order_id: str):
        uc = build_use_cases()["mark_order_no_show"]
        result = uc.execute(
            tenant_id=request.tenant.id,
            actor_id=request.user.id,
            actor_canteen_id=request.user.canteen_id,
            order_id=_parse_uuid(order_id, "order_id"),
        )
        return Response(result, status=status.HTTP_200_OK)
