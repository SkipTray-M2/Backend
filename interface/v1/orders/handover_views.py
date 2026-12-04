"""DRF APIViews for Cryptographic Counter Handover (/api/v1/orders/*)."""

from __future__ import annotations

from uuid import UUID

from django.conf import settings
from rest_framework import serializers, status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from application.orders.override_collection import ManualCollectionOverrideCommand
from application.orders.reset_otp import ResetOTPAttemptsCommand
from application.orders.verify_pickup import HandoverActor, VerifyPickupCommand
from domain.common.exceptions import ForbiddenDomainException, ValidationDomainException
from infrastructure.auth.authentication import SupabaseJWTAuthentication
from infrastructure.auth.permissions import (
    IsCanteenAdmin,
    IsCanteenStaffOrAdmin,
    ResolveTenantPermission,
)
from interface.v1.container import build_dev4_use_cases
from interface.v1.exceptions import v1_exception_handler


class VerifyPickupRequestSerializer(serializers.Serializer):
    order_id = serializers.UUIDField(required=True)
    otp_code = serializers.CharField(required=True, min_length=6, max_length=6)


class OverrideCollectionRequestSerializer(serializers.Serializer):
    reason = serializers.CharField(required=True, allow_blank=True)


def _client_ip(request: Request) -> str | None:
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
    except (TypeError, ValueError) as exc:
        raise ValidationDomainException(
            f"Invalid UUID for '{field_name}'.", code="INVALID_UUID"
        ) from exc


def _extract_actor(request: Request) -> HandoverActor:
    user = request.user
    tenant = getattr(request, "tenant", None)
    raw_tenant_id = getattr(tenant, "id", None) or getattr(user, "tenant_id", None)
    raw_user_id = getattr(user, "id", None)
    if raw_user_id is None or raw_tenant_id is None:
        raise ForbiddenDomainException("Missing tenant or user context.")
    raw_canteen_id = getattr(user, "canteen_id", None)
    return HandoverActor(
        user_id=_parse_uuid(raw_user_id, "user_id"),
        tenant_id=_parse_uuid(raw_tenant_id, "tenant_id"),
        canteen_id=_parse_uuid(raw_canteen_id, "canteen_id")
        if raw_canteen_id is not None
        else None,
        role=str(getattr(user, "role", "")),
        ip_address=_client_ip(request),
    )


class BaseHandoverAPIView(APIView):
    """Base view enforcing SupabaseJWTAuthentication and { error, code } handling."""

    authentication_classes = (SupabaseJWTAuthentication,)
    permission_classes = (ResolveTenantPermission, IsCanteenStaffOrAdmin)

    def get_exception_handler(self):
        return v1_exception_handler

    def dispatch(self, request, *args, **kwargs):
        try:
            return super().dispatch(request, *args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            return v1_exception_handler(exc, {"view": self, "request": request})


class VerifyPickupView(BaseHandoverAPIView):
    """POST /api/v1/orders/verify-pickup"""

    def post(self, request: Request) -> Response:
        serializer = VerifyPickupRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        cmd = VerifyPickupCommand(
            order_id=data["order_id"],
            otp_code=data["otp_code"],
            actor=_extract_actor(request),
        )
        result = build_dev4_use_cases()["verify_pickup"].execute(cmd)

        return Response(
            {
                "order_id": str(result.order_id),
                "status": result.status,
                "collected_at": result.collected_at.isoformat(),
                "otp_used_at": result.otp_used_at.isoformat(),
            },
            status=status.HTTP_200_OK,
        )


class ResetOTPView(BaseHandoverAPIView):
    """POST /api/v1/orders/{id}/reset-otp (IsCanteenAdmin)"""

    permission_classes = (ResolveTenantPermission, IsCanteenAdmin)

    def post(self, request: Request, order_id: str) -> Response:
        cmd = ResetOTPAttemptsCommand(
            order_id=_parse_uuid(order_id, "order_id"),
            actor=_extract_actor(request),
        )
        result = build_dev4_use_cases()["reset_otp"].execute(cmd)

        return Response(
            {
                "order_id": str(result.order_id),
                "challenge_id": str(result.challenge_id),
                "status": result.status,
                "attempts": result.attempts,
            },
            status=status.HTTP_200_OK,
        )


class OverrideCollectionView(BaseHandoverAPIView):
    """POST /api/v1/orders/{id}/override-collection"""

    def post(self, request: Request, order_id: str) -> Response:
        serializer = OverrideCollectionRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        cmd = ManualCollectionOverrideCommand(
            order_id=_parse_uuid(order_id, "order_id"),
            reason=serializer.validated_data["reason"],
            actor=_extract_actor(request),
        )
        result = build_dev4_use_cases()["override_collection"].execute(cmd)

        return Response(
            {
                "order_id": str(result.order_id),
                "status": result.status,
                "collected_at": result.collected_at.isoformat(),
                "reason": result.reason,
            },
            status=status.HTTP_200_OK,
        )
