"""Multi-canteen list, create, and safe deletion views for PRD 4B."""

from __future__ import annotations

from rest_framework import status
from rest_framework.response import Response

from application.canteens.create_canteen import CreateCanteenCommand
from application.canteens.delete_canteen import DeleteCanteenCommand
from application.canteens.update_canteen import UpdateCanteenCommand
from infrastructure.auth.permissions import (
    IsUniAdmin,
    MustChangePasswordCompleted,
    ResolveTenantPermission,
)
from interface.api.v1.uni_admin.base import (
    BaseAuthenticatedV1APIView,
    BaseUniAdminAPIView,
    resolve_request_tenant,
)
from interface.api.v1.uni_admin.serializers import (
    CreateCanteenSerializer,
    UpdateCanteenSerializer,
)
from interface.v1.container import build_use_cases
from interface.v1.views import (
    _assert_actor_canteen_query_scope,
    _client_ip,
    _parse_uuid,
)


class CanteenListCreateView(BaseAuthenticatedV1APIView):
    def get_permissions(self):
        if self.request.method == "GET":
            return [ResolveTenantPermission(), MustChangePasswordCompleted()]
        return [IsUniAdmin(), MustChangePasswordCompleted()]

    def get(self, request):
        _assert_actor_canteen_query_scope(
            request,
            "Cannot access another canteen.",
        )
        canteens = build_use_cases()["uni_list_canteens"].execute(
            actor_role=request.user.role,
            actor_tenant_id=request.user.tenant_id,
            resolved_tenant_id=request.tenant.id,
            actor_canteen_id=getattr(request.user, "canteen_id", None),
        )
        return Response({"results": canteens}, status=status.HTTP_200_OK)

    def post(self, request):
        tenant = resolve_request_tenant(request)
        serializer = CreateCanteenSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        cmd = CreateCanteenCommand(
            actor_id=request.user.id,
            actor_role=request.user.role,
            actor_tenant_id=request.user.tenant_id,
            resolved_tenant_id=tenant["id"],
            name=serializer.validated_data["name"],
            code=serializer.validated_data.get("code") or None,
            ip_address=_client_ip(request),
        )
        canteen = build_use_cases()["uni_create_canteen"].execute(cmd)
        return Response(canteen, status=status.HTTP_201_CREATED)


class CanteenDeleteView(BaseUniAdminAPIView):
    def _update(self, request, canteen_id):
        tenant = resolve_request_tenant(request)
        cid = _parse_uuid(canteen_id, "canteen_id")
        serializer = UpdateCanteenSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        cmd = UpdateCanteenCommand(
            actor_id=request.user.id,
            actor_role=request.user.role,
            actor_tenant_id=request.user.tenant_id,
            resolved_tenant_id=tenant["id"],
            canteen_id=cid,
            name=serializer.validated_data.get("name"),
            code=serializer.validated_data.get("code"),
            is_active=serializer.validated_data.get("is_active"),
            ip_address=_client_ip(request),
        )
        updated = build_use_cases()["uni_update_canteen"].execute(cmd)
        return Response(updated, status=status.HTTP_200_OK)

    def patch(self, request, canteen_id):
        return self._update(request, canteen_id)

    def put(self, request, canteen_id):
        return self._update(request, canteen_id)

    def delete(self, request, canteen_id):
        tenant = resolve_request_tenant(request)
        cid = _parse_uuid(canteen_id, "canteen_id")
        cmd = DeleteCanteenCommand(
            actor_id=request.user.id,
            actor_role=request.user.role,
            actor_tenant_id=request.user.tenant_id,
            resolved_tenant_id=tenant["id"],
            canteen_id=cid,
            ip_address=_client_ip(request),
        )
        build_use_cases()["uni_delete_canteen"].execute(cmd)
        return Response(status=status.HTTP_204_NO_CONTENT)


CanteenDetailView = CanteenDeleteView
