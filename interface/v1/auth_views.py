"""Public mobile authentication and token refresh views with Guest expiry enforcement."""

from __future__ import annotations

from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle, ScopedRateThrottle
from rest_framework.views import APIView

from application.accounts.auth_sessions import MobileLoginCommand, RefreshTokenCommand
from interface.api.v1.uni_admin.serializers import MobileLoginSerializer, RefreshTokenSerializer
from interface.v1.container import build_use_cases
from interface.v1.exceptions import v1_exception_handler
from interface.v1.views import _client_ip


class MobileLoginView(APIView):
    """Authenticate credentials via Supabase Auth and enforce Guest expiry before token issuance."""

    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [AnonRateThrottle, ScopedRateThrottle]
    throttle_scope = "login"

    def get_exception_handler(self):
        return v1_exception_handler

    def post(self, request):
        serializer = MobileLoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        cmd = MobileLoginCommand(
            email=serializer.validated_data["email"],
            password=serializer.validated_data["password"],
            ip_address=_client_ip(request),
        )
        data = build_use_cases()["mobile_login"].execute(cmd)
        return Response(data, status=status.HTTP_200_OK)


class TokenRefreshView(APIView):
    """Refresh session tokens while blocking and revoking expired Guest accounts."""

    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [AnonRateThrottle]

    def get_exception_handler(self):
        return v1_exception_handler

    def post(self, request):
        serializer = RefreshTokenSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        cmd = RefreshTokenCommand(
            refresh_token=serializer.validated_data["refresh_token"],
            ip_address=_client_ip(request),
        )
        data = build_use_cases()["refresh_token"].execute(cmd)
        return Response(data, status=status.HTTP_200_OK)
