"""Canteen Admin Menu CRUD views (/api/v1/canteens/{id}/items...)."""

from __future__ import annotations

from uuid import UUID

from rest_framework import serializers, status
from rest_framework.response import Response

from application.canteens.upsert_menu_item import (
    delete_menu_item,
    list_canteen_menu_items,
    upsert_menu_item,
)
from infrastructure.persistence.canteen_admin_repositories import (
    DjangoCanteenInventoryRepository,
    DjangoCanteenMenuRepository,
)
from infrastructure.persistence.uow import DjangoUnitOfWork
from interface.v1.canteen_admin import CanteenAdminAPIView


class MenuItemInputSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=100)
    description = serializers.CharField(required=False, allow_blank=True, default="")
    price = serializers.DecimalField(max_digits=10, decimal_places=2)
    veg_non_veg = serializers.CharField(max_length=16)
    category = serializers.CharField(max_length=80)
    prep_time_minutes = serializers.IntegerField()
    gst_rate_percent = serializers.DecimalField(max_digits=5, decimal_places=2, required=False, default="5.00")
    hsn_code = serializers.CharField(max_length=16, required=False, default="996331")
    inv_product_id = serializers.UUIDField(required=False, allow_null=True, default=None)
    is_sold_out = serializers.BooleanField(required=False, default=False)
    is_active = serializers.BooleanField(required=False, default=True)


def _serialize_menu_item(item) -> dict:
    return {
        "id": str(item.id),
        "tenant_id": str(item.tenant_id),
        "canteen_id": str(item.canteen_id),
        "name": item.name,
        "description": item.description,
        "price": str(item.price),
        "veg_non_veg": item.veg_non_veg,
        "category": item.category,
        "prep_time_minutes": item.prep_time_minutes,
        "gst_rate_percent": str(item.gst_rate_percent),
        "hsn_code": item.hsn_code,
        "inv_product_id": str(item.inv_product_id) if item.inv_product_id else None,
        "is_sold_out": item.is_sold_out,
        "is_active": item.is_active,
    }


class CanteenMenuListCreateView(CanteenAdminAPIView):
    def get(self, request, canteen_id: str):
        items = list_canteen_menu_items(
            actor=request.user,
            canteen_id=UUID(canteen_id),
            menu_repo=DjangoCanteenMenuRepository(),
        )
        return Response({"items": [_serialize_menu_item(i) for i in items]}, status=status.HTTP_200_OK)

    def post(self, request, canteen_id: str):
        serializer = MenuItemInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        item = upsert_menu_item(
            actor=request.user,
            canteen_id=UUID(canteen_id),
            payload=serializer.validated_data,
            menu_repo=DjangoCanteenMenuRepository(),
            inventory_repo=DjangoCanteenInventoryRepository(),
            uow=DjangoUnitOfWork(),
        )
        return Response(_serialize_menu_item(item), status=status.HTTP_201_CREATED)


class CanteenMenuDetailView(CanteenAdminAPIView):
    def patch(self, request, canteen_id: str, item_id: str):
        serializer = MenuItemInputSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        item = upsert_menu_item(
            actor=request.user,
            canteen_id=UUID(canteen_id),
            item_id=UUID(item_id),
            payload=serializer.validated_data,
            menu_repo=DjangoCanteenMenuRepository(),
            inventory_repo=DjangoCanteenInventoryRepository(),
            uow=DjangoUnitOfWork(),
        )
        return Response(_serialize_menu_item(item), status=status.HTTP_200_OK)

    def delete(self, request, canteen_id: str, item_id: str):
        delete_menu_item(
            actor=request.user,
            canteen_id=UUID(canteen_id),
            item_id=UUID(item_id),
            menu_repo=DjangoCanteenMenuRepository(),
            uow=DjangoUnitOfWork(),
        )
        return Response(status=status.HTTP_204_NO_CONTENT)
