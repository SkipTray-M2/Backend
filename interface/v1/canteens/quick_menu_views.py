"""DRF APIViews for Live Kitchen Menu Controls (/api/v1/canteens/items/*)."""

from __future__ import annotations

from uuid import UUID

from rest_framework import serializers, status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from application.canteens.tag_special import ActorContext, TagItemAsSpecialCommand
from application.canteens.toggle_sold_out import ToggleItemSoldOutCommand
from domain.common.exceptions import ForbiddenDomainException, ValidationDomainException
from infrastructure.auth.authentication import SupabaseJWTAuthentication
from infrastructure.auth.permissions import IsCanteenStaffOrAdmin, ResolveTenantPermission
from interface.v1.container import build_dev4_use_cases
from interface.v1.exceptions import v1_exception_handler


class TagSpecialRequestSerializer(serializers.Serializer):
    is_special = serializers.BooleanField(required=True)
    special_tag = serializers.CharField(
        required=False,
        allow_null=True,
        allow_blank=True,
    )
    special_expires_at = serializers.DateTimeField(required=False, allow_null=True)


class ToggleSoldOutRequestSerializer(serializers.Serializer):
    is_sold_out = serializers.BooleanField(
        required=False, allow_null=True, default=None
    )


def _parse_uuid(raw: UUID | str, field_name: str) -> UUID:
    if isinstance(raw, UUID):
        return raw
    try:
        return UUID(str(raw).strip())
    except (TypeError, ValueError) as exc:
        raise ValidationDomainException(
            f"Invalid UUID for '{field_name}'.", code="INVALID_UUID"
        ) from exc


def _extract_actor(request: Request) -> ActorContext:
    user = request.user
    tenant = getattr(request, "tenant", None)
    raw_tenant_id = getattr(tenant, "id", None) or getattr(user, "tenant_id", None)
    raw_user_id = getattr(user, "id", None)
    if raw_user_id is None or raw_tenant_id is None:
        raise ForbiddenDomainException("Missing tenant or user context.")
    raw_canteen_id = getattr(user, "canteen_id", None)
    return ActorContext(
        user_id=_parse_uuid(raw_user_id, "user_id"),
        tenant_id=_parse_uuid(raw_tenant_id, "tenant_id"),
        canteen_id=_parse_uuid(raw_canteen_id, "canteen_id")
        if raw_canteen_id is not None
        else None,
        role=str(getattr(user, "role", "")),
    )


class BaseQuickMenuAPIView(APIView):
    """Base view enforcing SupabaseJWTAuthentication, canteen staff/admin access, and { error, code } handling."""

    authentication_classes = (SupabaseJWTAuthentication,)
    permission_classes = (ResolveTenantPermission, IsCanteenStaffOrAdmin)

    def get_exception_handler(self):
        return v1_exception_handler

    def dispatch(self, request, *args, **kwargs):
        try:
            return super().dispatch(request, *args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            return v1_exception_handler(exc, {"view": self, "request": request})


class ItemSpecialUpdateView(BaseQuickMenuAPIView):
    """PATCH /api/v1/canteens/items/{id}/special"""

    def patch(self, request: Request, item_id: str) -> Response:
        serializer = TagSpecialRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        cmd = TagItemAsSpecialCommand(
            item_id=_parse_uuid(item_id, "item_id"),
            actor=_extract_actor(request),
            is_special=data["is_special"],
            special_tag=data.get("special_tag"),
            special_expires_at=data.get("special_expires_at"),
        )
        result = build_dev4_use_cases()["tag_special"].execute(cmd)

        return Response(
            {
                "id": str(result.id),
                "canteen_id": str(result.canteen_id),
                "is_special": result.is_special,
                "special_tag": result.special_tag,
                "special_expires_at": (
                    result.special_expires_at.isoformat()
                    if result.special_expires_at is not None
                    else None
                ),
            },
            status=status.HTTP_200_OK,
        )


class ItemSoldOutToggleView(BaseQuickMenuAPIView):
    """PATCH /api/v1/canteens/items/{id}/sold-out"""

    def patch(self, request: Request, item_id: str) -> Response:
        serializer = ToggleSoldOutRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        cmd = ToggleItemSoldOutCommand(
            item_id=_parse_uuid(item_id, "item_id"),
            actor=_extract_actor(request),
            is_sold_out=serializer.validated_data.get("is_sold_out"),
        )
        result = build_dev4_use_cases()["toggle_sold_out"].execute(cmd)

        return Response(
            {
                "id": str(result.id),
                "canteen_id": str(result.canteen_id),
                "is_sold_out": result.is_sold_out,
            },
            status=status.HTTP_200_OK,
        )
