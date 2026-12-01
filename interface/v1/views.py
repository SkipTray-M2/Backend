"""DRF APIViews for PRD 5B Super Admin Control Plane (/api/v1/)."""

from __future__ import annotations

from uuid import UUID

from django.conf import settings
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from application.accounts.use_cases import ProvisionTenantAdminCommand
from application.tenants.use_cases import (
    CreateTenantCommand,
    DeleteTenantCommand,
    ToggleTenantStatusCommand,
    UpdateTenantSettingsCommand,
)
from domain.common.exceptions import ValidationDomainException
from infrastructure.auth.authentication import SupabaseJWTAuthentication
from infrastructure.auth.permissions import IsSuperAdmin
from interface.v1.container import build_use_cases
from interface.v1.exceptions import v1_exception_handler
from interface.v1.serializers import (
    CreateTenantSerializer,
    ProvisionUniAdminSerializer,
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


class BaseSuperAdminAPIView(APIView):
    """Base view enforcing SupabaseJWTAuthentication, IsSuperAdmin, and { error, code } handling."""

    authentication_classes = [SupabaseJWTAuthentication]
    permission_classes = [IsSuperAdmin]

    def get_exception_handler(self):
        return v1_exception_handler

    def dispatch(self, request, *args, **kwargs):
        try:
            return super().dispatch(request, *args, **kwargs)
        except Exception as exc:
            return v1_exception_handler(exc, {"view": self, "request": request})


class SuperAdminMeView(BaseSuperAdminAPIView):
    def get(self, request):
        user = request.user
        return Response(
            {
                "id": str(user.id),
                "email": user.email,
                "name": user.name,
                "role": user.role,
                "tenant_id": str(user.tenant_id) if user.tenant_id else None,
                "canteen_id": str(user.canteen_id) if user.canteen_id else None,
                "must_change_password": user.must_change_password,
            },
            status=status.HTTP_200_OK,
        )


class PlatformMetricsView(BaseSuperAdminAPIView):
    def get(self, request):
        uc = build_use_cases()["get_platform_metrics"]
        data = uc.execute(actor_role=request.user.role)
        return Response(data, status=status.HTTP_200_OK)


class TenantListCreateView(BaseSuperAdminAPIView):
    def get(self, request):
        uc = build_use_cases()["list_tenants"]
        data = uc.execute(
            actor_role=request.user.role,
            query=request.GET.get("q"),
            is_active=_parse_optional_bool(request.GET.get("is_active"), "is_active"),
            page=_parse_int(request.GET.get("page"), 1, "page"),
            page_size=_parse_int(request.GET.get("page_size"), 20, "page_size"),
        )
        return Response(data, status=status.HTTP_200_OK)

    def post(self, request):
        serializer = CreateTenantSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        uc = build_use_cases()["create_tenant"]
        created = uc.execute(
            CreateTenantCommand(
                actor_id=request.user.id,
                actor_role=request.user.role,
                ip_address=_client_ip(request),
                **serializer.validated_data,
            )
        )
        return Response(created, status=status.HTTP_201_CREATED)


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
        )
        return Response(data, status=status.HTTP_200_OK)
