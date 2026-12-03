"""DRF APIViews for PRD 3B Canteen Staff Listing & Provisioning."""

from __future__ import annotations

from rest_framework import serializers, status
from rest_framework.request import Request
from rest_framework.response import Response

from application.accounts.provision_staff import ProvisionCanteenStaffCommand
from interface.v1.canteens.admin_views import (
    BaseCanteenAdminAPIView,
    extract_admin_actor,
)
from interface.v1.container import build_prd3b_admin_ops_use_cases


class ProvisionStaffSerializer(serializers.Serializer):
    name = serializers.CharField(required=True)
    email = serializers.CharField(required=True)
    password = serializers.CharField(required=True, write_only=True)
    id_number = serializers.CharField(
        required=False, allow_null=True, allow_blank=True, default=None
    )


class CanteenStaffListView(BaseCanteenAdminAPIView):
    """GET /api/v1/accounts/staff"""

    def get(self, request: Request) -> Response:
        staff = build_prd3b_admin_ops_use_cases()["list_staff"].execute(
            actor=extract_admin_actor(request)
        )
        return Response(
            {
                "results": [
                    {
                        "id": str(s.id),
                        "name": s.name,
                        "id_number": s.id_number,
                        "role": s.role,
                        "canteen_id": str(s.canteen_id),
                        "must_change_password": s.must_change_password,
                    }
                    for s in staff
                ]
            },
            status=status.HTTP_200_OK,
        )


class ProvisionStaffView(BaseCanteenAdminAPIView):
    """POST /api/v1/accounts/provision-staff"""

    def post(self, request: Request) -> Response:
        serializer = ProvisionStaffSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        d = serializer.validated_data

        created = build_prd3b_admin_ops_use_cases()["provision_staff"].execute(
            ProvisionCanteenStaffCommand(
                actor=extract_admin_actor(request),
                name=d["name"],
                email=d["email"],
                password=d["password"],
                id_number=d.get("id_number"),
            )
        )
        return Response(
            {
                "id": str(created.id),
                "name": created.name,
                "id_number": created.id_number,
                "role": created.role,
                "canteen_id": str(created.canteen_id),
                "must_change_password": created.must_change_password,
            },
            status=status.HTTP_201_CREATED,
        )
