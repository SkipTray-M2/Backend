"""Canteen Admin Inventory & Daily Food views (/api/v1/canteens/{id}/inventory/...)."""

from __future__ import annotations

from uuid import UUID

from rest_framework import serializers, status
from rest_framework.response import Response

from application.canteens.record_daily_food import record_daily_food
from application.canteens.record_stock_movement import (
    create_inventory_product,
    list_inventory_ledger,
    list_inventory_products,
    record_stock_movement,
)
from infrastructure.persistence.canteen_admin_repositories import (
    DjangoCanteenInventoryRepository,
    DjangoCanteenMenuRepository,
)
from infrastructure.persistence.uow import DjangoUnitOfWork
from interface.v1.canteen_admin import CanteenAdminAPIView


class InvProductCreateSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=120)
    unit = serializers.CharField(max_length=32, required=False, default="pcs")
    current_stock = serializers.DecimalField(max_digits=10, decimal_places=2, required=False, default="0.00")
    reorder_level = serializers.DecimalField(max_digits=10, decimal_places=2, required=False, default="0.00")


class StockMovementSerializer(serializers.Serializer):
    product_id = serializers.UUIDField()
    movement_type = serializers.CharField(max_length=32)
    quantity_delta = serializers.DecimalField(max_digits=10, decimal_places=2)
    reason = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")


class DailyFoodSerializer(serializers.Serializer):
    item_id = serializers.UUIDField()
    record_date = serializers.DateField()
    prepared_qty = serializers.IntegerField()
    leftover_qty = serializers.IntegerField()
    notes = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")


def _serialize_product(p) -> dict:
    return {
        "id": str(p.id),
        "canteen_id": str(p.canteen_id),
        "name": p.name,
        "unit": p.unit,
        "current_stock": str(p.current_stock),
        "reorder_level": str(p.reorder_level),
    }


def _serialize_tx(tx) -> dict:
    return {
        "id": str(tx.id),
        "product_id": str(tx.product_id),
        "actor_id": str(tx.actor_id),
        "movement_type": tx.movement_type,
        "quantity_delta": str(tx.quantity_delta),
        "resulting_stock": str(tx.resulting_stock),
        "reason": tx.reason,
        "created_at": tx.created_at.isoformat() if tx.created_at else None,
    }


class InventoryProductListCreateView(CanteenAdminAPIView):
    def get(self, request, canteen_id: str):
        products = list_inventory_products(
            actor=request.user,
            canteen_id=UUID(canteen_id),
            inventory_repo=DjangoCanteenInventoryRepository(),
        )
        return Response({"products": [_serialize_product(p) for p in products]}, status=status.HTTP_200_OK)

    def post(self, request, canteen_id: str):
        serializer = InvProductCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        product = create_inventory_product(
            actor=request.user,
            canteen_id=UUID(canteen_id),
            inventory_repo=DjangoCanteenInventoryRepository(),
            uow=DjangoUnitOfWork(),
            **serializer.validated_data,
        )
        return Response(_serialize_product(product), status=status.HTTP_201_CREATED)


class InventoryLedgerView(CanteenAdminAPIView):
    def get(self, request, canteen_id: str):
        product_id_raw = request.query_params.get("product_id")
        product_uuid = UUID(product_id_raw) if product_id_raw else None
        txs = list_inventory_ledger(
            actor=request.user,
            canteen_id=UUID(canteen_id),
            inventory_repo=DjangoCanteenInventoryRepository(),
            product_id=product_uuid,
        )
        return Response({"transactions": [_serialize_tx(t) for t in txs]}, status=status.HTTP_200_OK)


class InventoryMovementCreateView(CanteenAdminAPIView):
    def post(self, request, canteen_id: str):
        serializer = StockMovementSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        result = record_stock_movement(
            actor=request.user,
            canteen_id=UUID(canteen_id),
            inventory_repo=DjangoCanteenInventoryRepository(),
            menu_repo=DjangoCanteenMenuRepository(),
            uow=DjangoUnitOfWork(),
            **serializer.validated_data,
        )
        return Response(
            {
                "transaction_id": str(result["transaction_id"]),
                "product_id": str(result["product_id"]),
                "movement_type": result["movement_type"],
                "quantity_delta": str(result["quantity_delta"]),
                "current_stock": str(result["current_stock"]),
                "is_sold_out_synced": result["is_sold_out_synced"],
                "synced_menu_items_count": result["synced_menu_items_count"],
            },
            status=status.HTTP_201_CREATED,
        )


class DailyFoodRecordView(CanteenAdminAPIView):
    def post(self, request, canteen_id: str):
        serializer = DailyFoodSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        record = record_daily_food(
            actor=request.user,
            canteen_id=UUID(canteen_id),
            menu_repo=DjangoCanteenMenuRepository(),
            inventory_repo=DjangoCanteenInventoryRepository(),
            uow=DjangoUnitOfWork(),
            **serializer.validated_data,
        )
        return Response(
            {
                "id": str(record.id),
                "item_id": str(record.item_id),
                "record_date": record.record_date.isoformat(),
                "prepared_qty": record.prepared_qty,
                "leftover_qty": record.leftover_qty,
                "notes": record.notes,
            },
            status=status.HTTP_200_OK,
        )
