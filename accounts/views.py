from uuid import UUID
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import IsSuperAdmin, IsUniAdmin
from accounts.serializers import (
    AdminProvisioningAuditLogSerializer,
    CampusRegisterSerializer,
    ProvisionAdminSerializer,
    SuspendUserSerializer,
    TenantLoginSerializer,
    UserProfileSerializer,
)
from accounts.services import (
    authenticate_tenant_user,
    provision_privileged_user,
    register_campus_user,
    suspend_or_unsuspend_user,
)


class CampusRegisterView(APIView):
    permission_classes = [AllowAny]
    throttle_scope = "register"

    def post(self, request):
        serializer = CampusRegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        user, tokens = register_campus_user(
            request=request,
            **serializer.validated_data,
        )
        return Response(
            {
                "user": UserProfileSerializer(user).data,
                "tokens": tokens,
            },
            status=status.HTTP_201_CREATED,
        )


class TenantLoginView(APIView):
    permission_classes = [AllowAny]
    throttle_scope = "login"

    def post(self, request):
        serializer = TenantLoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        user, tokens = authenticate_tenant_user(
            request=request,
            **serializer.validated_data,
        )
        return Response(
            {
                "user": UserProfileSerializer(user).data,
                "tokens": tokens,
            },
            status=status.HTTP_200_OK,
        )


class MeView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(
            UserProfileSerializer(request.user).data,
            status=status.HTTP_200_OK,
        )


class ProvisionAdminView(APIView):
    permission_classes = [IsSuperAdmin | IsUniAdmin]

    def post(self, request):
        serializer = ProvisionAdminSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        target_user, audit_log = provision_privileged_user(
            actor=request.user,
            request=request,
            **serializer.validated_data,
        )
        return Response(
            {
                "user": UserProfileSerializer(target_user).data,
                "audit_log": AdminProvisioningAuditLogSerializer(audit_log).data,
            },
            status=status.HTTP_201_CREATED,
        )


class SuspendUserView(APIView):
    permission_classes = [IsSuperAdmin | IsUniAdmin]

    def patch(self, request, user_id: UUID):
        serializer = SuspendUserSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        target_user = suspend_or_unsuspend_user(
            actor=request.user,
            target_user_id=user_id,
            suspended_until=serializer.validated_data["suspended_until"],
        )
        return Response(
            UserProfileSerializer(target_user).data,
            status=status.HTTP_200_OK,
        )