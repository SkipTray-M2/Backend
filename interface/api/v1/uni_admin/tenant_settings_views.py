"""Tenant Settings view for PRD 4B University Governance."""

from __future__ import annotations

from rest_framework import status
from rest_framework.response import Response

from application.tenants.update_settings import UpdateUniTenantSettingsCommand
from interface.api.v1.uni_admin.base import BaseUniAdminAPIView, resolve_request_tenant
from interface.api.v1.uni_admin.serializers import UpdateUniTenantSettingsSerializer
from interface.v1.container import build_use_cases
from interface.v1.views import _client_ip


class CurrentTenantSettingsView(BaseUniAdminAPIView):
    def get(self, request):
        tenant = resolve_request_tenant(request)
        return Response(tenant["settings"], status=status.HTTP_200_OK)

    def put(self, request):
        tenant = resolve_request_tenant(request)
        serializer = UpdateUniTenantSettingsSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        cmd = UpdateUniTenantSettingsCommand(
            actor_id=request.user.id,
            actor_role=request.user.role,
            actor_tenant_id=request.user.tenant_id,
            resolved_tenant_id=tenant["id"],
            display_name=serializer.validated_data["display_name"],
            logo_url=serializer.validated_data.get("logo_url") or "",
            primary_color=serializer.validated_data.get("primary_color", "#1B365D"),
            timezone=serializer.validated_data.get("timezone", "Asia/Kolkata"),
            ip_address=_client_ip(request),
        )
        data = build_use_cases()["uni_update_tenant_settings"].execute(cmd)
        return Response(data, status=status.HTTP_200_OK)
