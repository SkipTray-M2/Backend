"""DRF APIViews for PRD 1B Consumer Favorites and Push Device Registration."""

from __future__ import annotations

from uuid import UUID

from rest_framework import serializers, status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from application.accounts.device_use_cases import RegisterDeviceCommand
from application.accounts.favorites_use_cases import AddFavoriteCommand, FavoriteRecord
from domain.common.exceptions import ValidationDomainException
from infrastructure.auth.authentication import SupabaseJWTAuthentication
from infrastructure.auth.permissions import IsStudentOrTeacher
from interface.v1.container import build_prd1b_account_use_cases
from interface.v1.exceptions import v1_exception_handler


def _parse_uuid(raw: UUID | str, field_name: str) -> UUID:
    if isinstance(raw, UUID):
        return raw
    try:
        return UUID(str(raw).strip())
    except (TypeError, ValueError) as exc:
        raise ValidationDomainException(
            f"Invalid UUID for '{field_name}'.", code="INVALID_UUID"
        ) from exc


def _serialize_favorite(rec: FavoriteRecord) -> dict:
    return {
        "id": str(rec.id),
        "canteen_id": str(rec.canteen_id),
        "favorite_type": rec.favorite_type,
        "menu_item_id": str(rec.menu_item_id) if rec.menu_item_id is not None else None,
        "preset_name": rec.preset_name,
        "preset_items": rec.preset_items,
        "created_at": rec.created_at.isoformat() if rec.created_at else None,
    }


class AddFavoriteSerializer(serializers.Serializer):
    favorite_type = serializers.CharField(required=True)
    canteen_id = serializers.UUIDField(required=True)
    menu_item_id = serializers.UUIDField(required=False, allow_null=True, default=None)
    preset_name = serializers.CharField(
        required=False, allow_null=True, allow_blank=True, default=None
    )
    preset_items = serializers.ListField(
        child=serializers.DictField(), required=False, allow_null=True, default=None
    )


class RegisterDeviceSerializer(serializers.Serializer):
    push_token = serializers.CharField(required=True, allow_blank=True)
    platform = serializers.CharField(required=True)


class BaseConsumerAccountAPIView(APIView):
    authentication_classes = (SupabaseJWTAuthentication,)
    permission_classes = (IsStudentOrTeacher,)

    def get_exception_handler(self):
        return v1_exception_handler

    def dispatch(self, request, *args, **kwargs):
        try:
            return super().dispatch(request, *args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            return v1_exception_handler(exc, {"view": self, "request": request})


class FavoritesView(BaseConsumerAccountAPIView):
    """GET / POST / DELETE /api/v1/favorites/"""

    def get(self, request: Request) -> Response:
        user_id = _parse_uuid(request.user.id, "user_id")
        tenant_id = _parse_uuid(request.user.tenant_id, "tenant_id")
        items = build_prd1b_account_use_cases()["list_favorites"].execute(
            user_id=user_id, tenant_id=tenant_id
        )
        return Response(
            {"results": [_serialize_favorite(item) for item in items]},
            status=status.HTTP_200_OK,
        )

    def post(self, request: Request) -> Response:
        serializer = AddFavoriteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        cmd = AddFavoriteCommand(
            user_id=_parse_uuid(request.user.id, "user_id"),
            tenant_id=_parse_uuid(request.user.tenant_id, "tenant_id"),
            canteen_id=data["canteen_id"],
            favorite_type=data["favorite_type"],
            menu_item_id=data.get("menu_item_id"),
            preset_name=data.get("preset_name"),
            preset_items=data.get("preset_items"),
        )
        created = build_prd1b_account_use_cases()["add_favorite"].execute(cmd)
        return Response(_serialize_favorite(created), status=status.HTTP_201_CREATED)

    def delete(self, request: Request) -> Response:
        raw_id = request.query_params.get("id") or request.data.get("id")
        if not raw_id:
            raise ValidationDomainException(
                "Favorite 'id' query parameter or payload field is required.",
                code="MISSING_FAVORITE_ID",
            )
        fav_id = _parse_uuid(raw_id, "id")
        build_prd1b_account_use_cases()["delete_favorite"].execute(
            favorite_id=fav_id,
            user_id=_parse_uuid(request.user.id, "user_id"),
            tenant_id=_parse_uuid(request.user.tenant_id, "tenant_id"),
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class FavoriteDetailView(BaseConsumerAccountAPIView):
    """DELETE /api/v1/favorites/{favorite_id}/"""

    def delete(self, request: Request, favorite_id: str) -> Response:
        fav_id = _parse_uuid(favorite_id, "favorite_id")
        build_prd1b_account_use_cases()["delete_favorite"].execute(
            favorite_id=fav_id,
            user_id=_parse_uuid(request.user.id, "user_id"),
            tenant_id=_parse_uuid(request.user.tenant_id, "tenant_id"),
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class RegisterDeviceView(BaseConsumerAccountAPIView):
    """POST /api/v1/accounts/devices"""

    def post(self, request: Request) -> Response:
        serializer = RegisterDeviceSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        cmd = RegisterDeviceCommand(
            tenant_id=_parse_uuid(request.user.tenant_id, "tenant_id"),
            user_id=_parse_uuid(request.user.id, "user_id"),
            push_token=data["push_token"],
            platform=data["platform"],
        )
        rec = build_prd1b_account_use_cases()["register_device"].execute(cmd)
        return Response(
            {
                "id": str(rec.id),
                "push_token": rec.push_token,
                "platform": rec.platform,
                "is_active": rec.is_active,
                "updated_at": rec.updated_at.isoformat() if rec.updated_at else None,
            },
            status=status.HTTP_200_OK,
        )
