"""Consumer push device registration views (PRD 1B — Dev 2)."""

from __future__ import annotations

from rest_framework import serializers, status
from rest_framework.response import Response

from interface.v1.container import build_use_cases
from interface.v1.views import BaseConsumerAPIView


class DeviceRegisterSerializer(serializers.Serializer):
    push_token = serializers.CharField(max_length=512, trim_whitespace=True)
    platform = serializers.ChoiceField(choices=["IOS", "ANDROID"])

    def validate_push_token(self, value: str) -> str:
        cleaned = (value or "").strip()
        if not cleaned or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
            raise serializers.ValidationError("Provide a valid push_token without whitespace or control characters.")
        return cleaned


class RegisterDeviceView(BaseConsumerAPIView):
    """POST /api/v1/accounts/devices."""

    def post(self, request):
        serializer = DeviceRegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        uc = build_use_cases()["register_device"]
        data = uc.execute(
            tenant_id=request.tenant.id,
            user_id=request.user.id,
            **serializer.validated_data,
        )
        return Response(data, status=status.HTTP_200_OK)
