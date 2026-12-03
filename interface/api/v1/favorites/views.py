"""Consumer Favorites & Multi-Item Meal Presets views (PRD 1B — Dev 2)."""

from __future__ import annotations

from rest_framework import serializers, status
from rest_framework.response import Response

from interface.v1.container import build_use_cases
from interface.v1.views import BaseConsumerAPIView, _parse_uuid


class _StrictPositiveIntField(serializers.IntegerField):
    """Reject boolean values before DRF coerces True/False to 1/0."""

    def to_internal_value(self, data):
        if isinstance(data, bool):
            self.fail("invalid")
        return super().to_internal_value(data)


class FavoritePresetItemSerializer(serializers.Serializer):
    menu_item_id = serializers.UUIDField()
    quantity = _StrictPositiveIntField(min_value=1, default=1)


class FavoriteCreateSerializer(serializers.Serializer):
    favorite_type = serializers.ChoiceField(choices=["ITEM", "PRESET"])
    canteen_id = serializers.UUIDField()
    menu_item_id = serializers.UUIDField(required=False, allow_null=True, default=None)
    preset_name = serializers.CharField(
        max_length=80,
        required=False,
        allow_null=True,
        allow_blank=True,
        default=None,
    )
    preset_items = FavoritePresetItemSerializer(
        many=True,
        required=False,
        allow_null=True,
        default=None,
    )


class FavoritesListCreateView(BaseConsumerAPIView):
    """GET / POST / DELETE /api/v1/favorites/."""

    def get(self, request):
        uc = build_use_cases()["list_favorites"]
        data = uc.execute(tenant_id=request.tenant.id, user_id=request.user.id)
        return Response({"results": data}, status=status.HTTP_200_OK)

    def post(self, request):
        serializer = FavoriteCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        uc = build_use_cases()["add_favorite"]
        created = uc.execute(
            tenant_id=request.tenant.id,
            user_id=request.user.id,
            **serializer.validated_data,
        )
        return Response(created, status=status.HTTP_201_CREATED)

    def delete(self, request):
        raw_id = (
            request.GET.get("id")
            or request.GET.get("favorite_id")
            or (
                request.data.get("id") or request.data.get("favorite_id")
                if isinstance(request.data, dict)
                else None
            )
        )
        fav_id = _parse_uuid(raw_id or "", "id")
        uc = build_use_cases()["delete_favorite"]
        uc.execute(
            tenant_id=request.tenant.id,
            user_id=request.user.id,
            favorite_id=fav_id,
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class FavoriteDetailView(BaseConsumerAPIView):
    """DELETE /api/v1/favorites/{favorite_id}/."""

    def delete(self, request, favorite_id: str):
        fav_id = _parse_uuid(favorite_id, "favorite_id")
        uc = build_use_cases()["delete_favorite"]
        uc.execute(
            tenant_id=request.tenant.id,
            user_id=request.user.id,
            favorite_id=fav_id,
        )
        return Response(status=status.HTTP_204_NO_CONTENT)
