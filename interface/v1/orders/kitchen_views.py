"""DRF APIViews for PRD 2B Staff Kitchen Queue, Transitions, and Delay Broadcast."""

from __future__ import annotations

from uuid import UUID

from rest_framework import serializers, status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from application.orders.kitchen_queue import (
    BroadcastSlotDelayCommand,
    KitchenActor,
    TransitionKitchenOrderCommand,
)
from domain.common.exceptions import ForbiddenDomainException, ValidationDomainException
from infrastructure.auth.authentication import SupabaseJWTAuthentication
from infrastructure.auth.permissions import IsCanteenStaffOrAdmin
from interface.v1.container import build_prd2b_kitchen_use_cases
from interface.v1.exceptions import v1_exception_handler
from interface.v1.orders.consumer_views import serialize_order


def _parse_uuid(raw: UUID | str, field_name: str) -> UUID:
    if isinstance(raw, UUID):
        return raw
    try:
        return UUID(str(raw).strip())
    except (TypeError, ValueError) as exc:
        raise ValidationDomainException(
            f"Invalid UUID for '{field_name}'.", code="INVALID_UUID"
        ) from exc


def _extract_kitchen_actor(request: Request) -> KitchenActor:
    user = request.user
    tenant = getattr(request, "tenant", None)
    raw_tenant_id = getattr(tenant, "id", None) or getattr(user, "tenant_id", None)
    raw_user_id = getattr(user, "id", None)
    if raw_user_id is None or raw_tenant_id is None:
        raise ForbiddenDomainException("Missing tenant or user context.")
    raw_canteen_id = getattr(user, "canteen_id", None)
    return KitchenActor(
        user_id=_parse_uuid(raw_user_id, "user_id"),
        tenant_id=_parse_uuid(raw_tenant_id, "tenant_id"),
        canteen_id=(
            _parse_uuid(raw_canteen_id, "canteen_id")
            if raw_canteen_id is not None
            else None
        ),
        role=str(getattr(user, "role", "")),
    )


class RejectOrderSerializer(serializers.Serializer):
    reason = serializers.CharField(
        required=False, allow_null=True, allow_blank=True, default=None
    )


class BroadcastDelaySerializer(serializers.Serializer):
    slot_label = serializers.CharField(required=True)
    delay_minutes = serializers.IntegerField(required=True)
    reason = serializers.CharField(required=True, allow_blank=True)


class BaseKitchenAPIView(APIView):
    authentication_classes = (SupabaseJWTAuthentication,)
    permission_classes = (IsCanteenStaffOrAdmin,)

    def get_exception_handler(self):
        return v1_exception_handler

    def dispatch(self, request, *args, **kwargs):
        try:
            return super().dispatch(request, *args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            return v1_exception_handler(exc, {"view": self, "request": request})


class KitchenQueueView(BaseKitchenAPIView):
    """GET /api/v1/orders/kitchen-queue"""

    def get(self, request: Request) -> Response:
        orders = build_prd2b_kitchen_use_cases()["get_queue"].execute(
            actor=_extract_kitchen_actor(request)
        )
        return Response(
            {"results": [serialize_order(o) for o in orders]},
            status=status.HTTP_200_OK,
        )


class _KitchenTransitionBaseView(BaseKitchenAPIView):
    target_status: str = ""

    def post(self, request: Request, order_id: str) -> Response:
        reason = None
        if self.target_status == "REJECTED":
            serializer = RejectOrderSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            reason = serializer.validated_data.get("reason")

        cmd = TransitionKitchenOrderCommand(
            order_id=_parse_uuid(order_id, "order_id"),
            target_status=self.target_status,
            actor=_extract_kitchen_actor(request),
            reason=reason,
        )
        updated = build_prd2b_kitchen_use_cases()["transition_order"].execute(cmd)
        return Response(serialize_order(updated), status=status.HTTP_200_OK)


class AcceptOrderView(_KitchenTransitionBaseView):
    """POST /api/v1/orders/{order_id}/accept"""

    target_status = "ACCEPTED"


class RejectOrderView(_KitchenTransitionBaseView):
    """POST /api/v1/orders/{order_id}/reject"""

    target_status = "REJECTED"


class StartPrepView(_KitchenTransitionBaseView):
    """POST /api/v1/orders/{order_id}/start-prep"""

    target_status = "PREPARING"


class MarkReadyView(_KitchenTransitionBaseView):
    """POST /api/v1/orders/{order_id}/mark-ready"""

    target_status = "READY"


class BroadcastDelayView(BaseKitchenAPIView):
    """POST /api/v1/orders/broadcast-delay"""

    def post(self, request: Request) -> Response:
        serializer = BroadcastDelaySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        cmd = BroadcastSlotDelayCommand(
            slot_label=data["slot_label"],
            delay_minutes=data["delay_minutes"],
            reason=data["reason"],
            actor=_extract_kitchen_actor(request),
        )
        log = build_prd2b_kitchen_use_cases()["broadcast_delay"].execute(cmd)
        return Response(
            {
                "id": str(log.id),
                "canteen_id": str(log.canteen_id),
                "slot_label": log.slot_label,
                "delay_minutes": log.delay_minutes,
                "reason": log.reason,
                "affected_orders_count": log.affected_orders_count,
                "created_at": log.created_at.isoformat() if log.created_at else None,
            },
            status=status.HTTP_200_OK,
        )
