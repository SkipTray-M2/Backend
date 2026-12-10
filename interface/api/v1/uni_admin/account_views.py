"""Account, first-login password setup, canteen admin provisioning, and strike reset views."""

from __future__ import annotations

from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from application.accounts.complete_password_setup import CompletePasswordSetupCommand
from application.accounts.provision_canteen_admin import ProvisionCanteenAdminCommand
from application.accounts.reset_strikes import ResetStudentStrikesCommand
from application.tenants.resolve_tenant import IGNORED_SUBDOMAINS, verify_tenant_access
from domain.accounts.policies import SUPER_ADMIN_ROLE
from domain.common.exceptions import ForbiddenDomainException
from infrastructure.persistence.repositories import (
    DjangoAccountRepository,
    DjangoTenantRepository,
)
from interface.api.v1.uni_admin.base import (
    BaseAuthenticatedV1APIView,
    BaseUniAdminAPIView,
    resolve_request_tenant,
)
from interface.api.v1.uni_admin.serializers import (
    CompletePasswordSetupSerializer,
    MeSerializer,
    ProvisionCanteenAdminSerializer,
    ResetStudentStrikesSerializer,
    UpdateProfilePhoneSerializer,
)
from interface.v1.container import build_use_cases
from interface.v1.views import (
    _client_ip,
    _parse_int,
    _parse_optional_bool,
    _parse_optional_uuid,
    _parse_uuid,
)


class AccountMeView(BaseAuthenticatedV1APIView):
    """Returns authenticated user profile (plus tenant settings when tenant-bound)."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        tenant_data = None
        if user.role != SUPER_ADMIN_ROLE:
            if user.tenant_id is None:
                raise ForbiddenDomainException("Platform access restricted to SUPER_ADMIN.")
            tenant_data = DjangoTenantRepository().get_by_id(user.tenant_id)
            if tenant_data is None:
                raise ForbiddenDomainException("Tenant not found.")
        profile_data = DjangoAccountRepository().get_profile(user.id)
        payload = MeSerializer(
            {
                "user": user,
                "tenant_data": tenant_data,
                "profile_data": profile_data,
            }
        ).data
        return Response(payload, status=status.HTTP_200_OK)

    def patch(self, request):
        serializer = UpdateProfilePhoneSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        profile = build_use_cases()["update_profile_phone"].execute(
            user_id=request.user.id,
            phone=serializer.validated_data["phone"],
        )
        return Response({"phone": profile["phone"]}, status=status.HTTP_200_OK)


class CompletePasswordSetupView(BaseAuthenticatedV1APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        resolved_tenant_id = None
        if request.user.role != SUPER_ADMIN_ROLE:
            resolved_tenant_id = resolve_request_tenant(request)["id"]
        serializer = CompletePasswordSetupSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        cmd = CompletePasswordSetupCommand(
            actor_id=request.user.id,
            actor_tenant_id=request.user.tenant_id,
            resolved_tenant_id=resolved_tenant_id,
            new_password=serializer.validated_data["new_password"],
            actor_role=request.user.role,
            ip_address=_client_ip(request),
        )
        data = build_use_cases()["uni_complete_password_setup"].execute(cmd)
        return Response(data, status=status.HTTP_200_OK)


class CanteenAdminListView(BaseUniAdminAPIView):
    def get(self, request):
        tenant = resolve_request_tenant(request)
        canteen_id = _parse_optional_uuid(request.GET.get("canteen_id"), "canteen_id")
        data = build_use_cases()["uni_list_canteen_admins"].execute(
            actor_role=request.user.role,
            actor_tenant_id=request.user.tenant_id,
            resolved_tenant_id=tenant["id"],
            canteen_id=canteen_id,
            page=_parse_int(request.GET.get("page"), 1, "page"),
            page_size=_parse_int(request.GET.get("page_size"), 25, "page_size"),
        )
        return Response(data, status=status.HTTP_200_OK)


class ProvisionCanteenAdminView(BaseUniAdminAPIView):
    def post(self, request):
        tenant = resolve_request_tenant(request)
        serializer = ProvisionCanteenAdminSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        cmd = ProvisionCanteenAdminCommand(
            actor_id=request.user.id,
            actor_role=request.user.role,
            actor_tenant_id=request.user.tenant_id,
            resolved_tenant_id=tenant["id"],
            name=serializer.validated_data["name"],
            email=serializer.validated_data["email"],
            password=serializer.validated_data.get("password"),
            canteen_id=serializer.validated_data["canteen_id"],
            ip_address=_client_ip(request),
        )
        data = build_use_cases()["uni_provision_canteen_admin"].execute(cmd)
        return Response(data, status=status.HTTP_201_CREATED)


class StudentStrikeListView(BaseUniAdminAPIView):
    def get(self, request):
        tenant = resolve_request_tenant(request)
        page = _parse_int(request.GET.get("page"), 1, "page")
        page_size = _parse_int(request.GET.get("page_size"), 20, "page_size")
        suspended_only = _parse_optional_bool(request.GET.get("suspended_only"), "suspended_only") or False
        data = build_use_cases()["uni_list_strikes"].execute(
            actor_role=request.user.role,
            actor_tenant_id=request.user.tenant_id,
            resolved_tenant_id=tenant["id"],
            query=request.GET.get("q"),
            suspended_only=suspended_only,
            page=page,
            page_size=page_size,
        )
        return Response(data, status=status.HTTP_200_OK)


class ResetStudentStrikesView(BaseUniAdminAPIView):
    def post(self, request, user_id):
        tenant = resolve_request_tenant(request)
        target_uid = _parse_uuid(user_id, "user_id")
        serializer = ResetStudentStrikesSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        cmd = ResetStudentStrikesCommand(
            actor_id=request.user.id,
            actor_role=request.user.role,
            actor_tenant_id=request.user.tenant_id,
            resolved_tenant_id=tenant["id"],
            target_user_id=target_uid,
            reason=serializer.validated_data["reason"],
            ip_address=_client_ip(request),
        )
        data = build_use_cases()["uni_reset_strikes"].execute(cmd)
        return Response(data, status=status.HTTP_200_OK)
