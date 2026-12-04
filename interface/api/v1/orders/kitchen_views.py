"""Canteen Admin kitchen queue HTTP views (PRD 3B — Dev 3)."""

from __future__ import annotations

from rest_framework import serializers, status
from rest_framework.response import Response

from infrastructure.auth.permissions import (
    HasCompletedPasswordSetup,
    IsCanteenStaffOrAdmin,
    ResolveTenantPermission,
)
from interface.v1.container import build_use_cases
from interface.v1.views import _BaseV1APIView, _parse_uuid


class BaseKitchenAPIView(_BaseV1APIView):
    """Base view allowing STAFF or CANTEEN_ADMIN within their assigned canteen."""

    permission_classes = [
        ResolveTenantPermission,
        HasCompletedPasswordSetup,
        IsCanteenStaffOrAdmin,
    ]


class OrderStatusTransitionSerializer(serializers.Serializer):
    status = serializers.CharField(max_length=32)
    cancellation_reason = serializers.CharField(
        max_length=500,
        required=False,
        allow_null=True,
        allow_blank=True,
        default=None,
    )


class BatchPrepareOrdersSerializer(serializers.Serializer):
    order_ids = serializers.ListField(
        child=serializers.UUIDField(),
        allow_empty=False,
    )


class BroadcastPrepDelaySerializer(serializers.Serializer):
    slot_label = serializers.CharField(max_length=32)
    delay_minutes = serializers.IntegerField()
    reason = serializers.CharField(max_length=500)

    def validate_delay_minutes(self, value: int) -> int:
        raw = self.initial_data.get("delay_minutes") if isinstance(self.initial_data, dict) else None
        if isinstance(raw, bool):
            raise serializers.ValidationError("delay_minutes must be an integer, not a boolean.")
        return value


class KitchenQueueView(BaseKitchenAPIView):
    """GET /api/v1/orders/kitchen-queue."""

    def get(self, request):
        uc = build_use_cases()["get_kitchen_queue"]
        data = uc.execute(
            tenant_id=request.tenant.id,
            actor_canteen_id=request.user.canteen_id,
            status_filter=request.GET.get("status"),
            pickup_time=request.GET.get("pickup_time"),
        )
        return Response(data, status=status.HTTP_200_OK)


class OrderStatusTransitionView(BaseKitchenAPIView):
    """PATCH /api/v1/orders/{order_id}/status."""

    def patch(self, request, order_id: str):
        serializer = OrderStatusTransitionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        uc = build_use_cases()["transition_order_status"]
        updated = uc.execute(
            tenant_id=request.tenant.id,
            actor_canteen_id=request.user.canteen_id,
            order_id=_parse_uuid(order_id, "order_id"),
            target_status=serializer.validated_data["status"],
            cancellation_reason=serializer.validated_data.get("cancellation_reason"),
            actor_id=request.user.id,
        )
        return Response(updated, status=status.HTTP_200_OK)


class BatchPrepareOrdersView(BaseKitchenAPIView):
    """POST /api/v1/orders/batch-prepare."""

    def post(self, request):
        serializer = BatchPrepareOrdersSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        uc = build_use_cases()["batch_prepare_orders"]
        result = uc.execute(
            tenant_id=request.tenant.id,
            actor_canteen_id=request.user.canteen_id,
            order_ids=serializer.validated_data["order_ids"],
        )
        return Response(result, status=status.HTTP_200_OK)


class BroadcastPrepDelayView(BaseKitchenAPIView):
    """POST /api/v1/orders/broadcast-delay."""

    def post(self, request):
        serializer = BroadcastPrepDelaySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        uc = build_use_cases()["broadcast_prep_delay"]
        result = uc.execute(
            tenant_id=request.tenant.id,
            actor_canteen_id=request.user.canteen_id,
            actor_id=request.user.id,
            slot_label=serializer.validated_data["slot_label"],
            delay_minutes=serializer.validated_data["delay_minutes"],
            reason=serializer.validated_data["reason"],
        )
        return Response(result, status=status.HTTP_200_OK)
