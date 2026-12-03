"""Canteen Admin Staff listing & provisioning views (/api/v1/accounts/staff|provision-staff)."""

from __future__ import annotations

from rest_framework import serializers, status
from rest_framework.response import Response

from application.accounts.provision_staff import list_canteen_staff, provision_staff
from infrastructure.persistence.canteen_admin_repositories import DjangoCanteenStaffRepository
from infrastructure.persistence.repositories import DjangoAuditLogRepository
from infrastructure.persistence.uow import DjangoUnitOfWork
from infrastructure.supabase.client import SupabaseAdminClient
from interface.v1.canteen_admin import CanteenAdminAPIView


class ProvisionStaffSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=150)
    email = serializers.EmailField()
    password = serializers.CharField(min_length=8, write_only=True)


def _serialize_staff(profile) -> dict:
    return {
        "id": str(profile.id),
        "name": profile.name,
        "role": profile.role,
        "tenant_id": str(profile.tenant_id) if profile.tenant_id else None,
        "canteen_id": str(profile.canteen_id) if profile.canteen_id else None,
        "must_change_password": profile.must_change_password,
    }


class CanteenStaffListView(CanteenAdminAPIView):
    def get(self, request):
        staff = list_canteen_staff(
            actor=request.user,
            staff_repo=DjangoCanteenStaffRepository(),
        )
        return Response({"staff": [_serialize_staff(s) for s in staff]}, status=status.HTTP_200_OK)


class ProvisionStaffView(CanteenAdminAPIView):
    def post(self, request):
        serializer = ProvisionStaffSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        profile = provision_staff(
            actor=request.user,
            email=serializer.validated_data["email"],
            name=serializer.validated_data["name"],
            password=serializer.validated_data["password"],
            staff_repo=DjangoCanteenStaffRepository(),
            audit_repo=DjangoAuditLogRepository(),
            auth_gateway=SupabaseAdminClient(),
            uow=DjangoUnitOfWork(),
            ip_address=request.META.get("REMOTE_ADDR"),
        )
        return Response(_serialize_staff(profile), status=status.HTTP_201_CREATED)
