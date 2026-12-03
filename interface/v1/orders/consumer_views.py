"""DRF APIViews for PRD 1B Consumer Order Placement, Active Orders, and Cancellation."""

from __future__ import annotations

from uuid import UUID

from rest_framework import serializers, status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from application.orders.consumer_orders import CancelOrderCommand
from application.orders.place_order import (
    OrderDetailDTO,
    PlaceOrderCommand,
    PlaceOrderItemInput,
)
from application.orders.reorder import OneTapReorderCommand
from domain.common.exceptions import ValidationDomainException
from infrastructure.auth.authentication import SupabaseJWTAuthentication
from infrastructure.auth.permissions import IsStudentOrTeacher
from interface.v1.container import (
    build_prd1b_engagement_use_cases,
    build_prd1b_order_use_cases,
)
from interface.v1.exceptions import v1_exception_handler
from interface.v1.orders.handover_views import _client_ip


def _parse_uuid(raw: UUID | str, field_name: str) -> UUID:
    if isinstance(raw, UUID):
        return raw
    try:
        return UUID(str(raw).strip())
    except (TypeError, ValueError) as exc:
        raise ValidationDomainException(
            f"Invalid UUID for '{field_name}'.", code="INVALID_UUID"
        ) from exc


def serialize_order(dto: OrderDetailDTO) -> dict:
    return {
        "id": str(dto.id),
        "canteen_id": str(dto.canteen_id),
        "user_id": str(dto.user_id),
        "status": dto.status,
        "order_number": dto.order_number,
        "pickup_time": dto.pickup_time,
        "requested_pickup_time": (
            dto.requested_pickup_time.isoformat() if dto.requested_pickup_time else None
        ),
        "estimated_prep_duration_minutes": dto.estimated_prep_duration_minutes,
        "planned_prep_start_time": (
            dto.planned_prep_start_time.isoformat()
            if dto.planned_prep_start_time
            else None
        ),
        "target_ready_by_time": (
            dto.target_ready_by_time.isoformat() if dto.target_ready_by_time else None
        ),
        "is_takeaway": dto.is_takeaway,
        "total_tax_amount": f"{dto.total_tax_amount:.2f}",
        "created_at": dto.created_at.isoformat() if dto.created_at else None,
        "items": [
            {
                "id": str(it.id),
                "menu_item_id": str(it.menu_item_id),
                "quantity": it.quantity,
                "unit_price": f"{it.unit_price:.2f}",
            }
            for it in dto.items
        ],
    }


class OrderItemInputSerializer(serializers.Serializer):
    menu_item_id = serializers.UUIDField(required=True)
    quantity = serializers.IntegerField(required=True, min_value=1)


class PlaceOrderSerializer(serializers.Serializer):
    canteen_id = serializers.UUIDField(required=True)
    pickup_time = serializers.CharField(required=True)
    requested_pickup_time = serializers.DateTimeField(
        required=False, allow_null=True, default=None
    )
    is_takeaway = serializers.BooleanField(required=False, default=False)
    idempotency_key = serializers.UUIDField(required=True)
    items = OrderItemInputSerializer(many=True, allow_empty=False)


class CancelOrderSerializer(serializers.Serializer):
    cancellation_reason = serializers.CharField(
        required=False, allow_null=True, allow_blank=True, default=None
    )


class BaseConsumerOrderAPIView(APIView):
    authentication_classes = (SupabaseJWTAuthentication,)
    permission_classes = (IsStudentOrTeacher,)

    def get_exception_handler(self):
        return v1_exception_handler

    def dispatch(self, request, *args, **kwargs):
        try:
            return super().dispatch(request, *args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            return v1_exception_handler(exc, {"view": self, "request": request})


class PlaceOrderView(BaseConsumerOrderAPIView):
    """POST /api/v1/orders/"""

    def post(self, request: Request) -> Response:
        serializer = PlaceOrderSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        cmd = PlaceOrderCommand(
            user_id=_parse_uuid(request.user.id, "user_id"),
            tenant_id=_parse_uuid(request.user.tenant_id, "tenant_id"),
            canteen_id=data["canteen_id"],
            pickup_time=data["pickup_time"],
            requested_pickup_time=data.get("requested_pickup_time"),
            is_takeaway=bool(data.get("is_takeaway", False)),
            idempotency_key=data["idempotency_key"],
            items=[
                PlaceOrderItemInput(
                    menu_item_id=item["menu_item_id"],
                    quantity=item["quantity"],
                )
                for item in data["items"]
            ],
        )
        created = build_prd1b_order_use_cases()["place_order"].execute(cmd)
        return Response(serialize_order(created), status=status.HTTP_201_CREATED)


class ActiveOrdersView(BaseConsumerOrderAPIView):
    """GET /api/v1/orders/active"""

    def get(self, request: Request) -> Response:
        orders = build_prd1b_order_use_cases()["get_active_orders"].execute(
            user_id=_parse_uuid(request.user.id, "user_id"),
            tenant_id=_parse_uuid(request.user.tenant_id, "tenant_id"),
        )
        return Response(
            {"results": [serialize_order(o) for o in orders]},
            status=status.HTTP_200_OK,
        )


class CancelOrderView(BaseConsumerOrderAPIView):
    """POST /api/v1/orders/{order_id}/cancel"""

    def post(self, request: Request, order_id: str) -> Response:
        serializer = CancelOrderSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        cmd = CancelOrderCommand(
            order_id=_parse_uuid(order_id, "order_id"),
            user_id=_parse_uuid(request.user.id, "user_id"),
            tenant_id=_parse_uuid(request.user.tenant_id, "tenant_id"),
            cancellation_reason=serializer.validated_data.get("cancellation_reason"),
        )
        cancelled = build_prd1b_order_use_cases()["cancel_order"].execute(cmd)
        return Response(serialize_order(cancelled), status=status.HTTP_200_OK)


class ReorderPreviewSerializer(serializers.Serializer):
    source_type = serializers.CharField(required=True)
    source_id = serializers.UUIDField(required=True)


class ReorderExecuteSerializer(serializers.Serializer):
    source_type = serializers.CharField(required=True)
    source_id = serializers.UUIDField(required=True)
    pickup_time = serializers.CharField(required=False, allow_null=True, default=None)
    is_takeaway = serializers.BooleanField(required=False, default=False)
    exclude_item_ids = serializers.ListField(
        child=serializers.UUIDField(), required=False, default=list
    )
    idempotency_key = serializers.UUIDField(required=True)


class ReorderPreviewView(BaseConsumerOrderAPIView):
    """POST /api/v1/orders/reorder/preview"""

    def post(self, request: Request) -> Response:
        serializer = ReorderPreviewSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        res = build_prd1b_engagement_use_cases()["reorder_preview"].execute(
            source_type=data["source_type"],
            source_id=data["source_id"],
            user_id=_parse_uuid(request.user.id, "user_id"),
            tenant_id=_parse_uuid(request.user.tenant_id, "tenant_id"),
        )
        return Response(
            {
                "source_type": res.source_type,
                "source_id": str(res.source_id),
                "canteen_id": str(res.canteen_id),
                "has_price_changes": res.has_price_changes,
                "has_sold_out_items": res.has_sold_out_items,
                "next_feasible_slot": res.next_feasible_slot,
                "items": [
                    {
                        "menu_item_id": str(it.menu_item_id),
                        "name": it.name,
                        "quantity": it.quantity,
                        "previous_unit_price": (
                            f"{it.previous_unit_price:.2f}"
                            if it.previous_unit_price is not None
                            else None
                        ),
                        "current_unit_price": f"{it.current_unit_price:.2f}",
                        "price_changed": it.price_changed,
                        "is_sold_out": it.is_sold_out,
                    }
                    for it in res.items
                ],
            },
            status=status.HTTP_200_OK,
        )


class ReorderExecuteView(BaseConsumerOrderAPIView):
    """POST /api/v1/orders/reorder"""

    def post(self, request: Request) -> Response:
        serializer = ReorderExecuteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        cmd = OneTapReorderCommand(
            source_type=data["source_type"],
            source_id=data["source_id"],
            user_id=_parse_uuid(request.user.id, "user_id"),
            tenant_id=_parse_uuid(request.user.tenant_id, "tenant_id"),
            pickup_time=data.get("pickup_time"),
            is_takeaway=bool(data.get("is_takeaway", False)),
            exclude_item_ids=list(data.get("exclude_item_ids") or []),
            idempotency_key=data["idempotency_key"],
        )
        created = build_prd1b_engagement_use_cases()["reorder_execute"].execute(cmd)
        return Response(serialize_order(created), status=status.HTTP_201_CREATED)


class RequestCollectionOTPView(BaseConsumerOrderAPIView):
    """POST /api/v1/orders/{order_id}/request-otp"""

    def post(self, request: Request, order_id: str) -> Response:
        res = build_prd1b_engagement_use_cases()["request_otp"].execute(
            order_id=_parse_uuid(order_id, "order_id"),
            user_id=_parse_uuid(request.user.id, "user_id"),
            tenant_id=_parse_uuid(request.user.tenant_id, "tenant_id"),
            ip_address=_client_ip(request),
        )
        return Response(
            {
                "order_id": str(res.order_id),
                "otp_code": res.otp_code,
                "qr_payload": res.qr_payload,
                "expires_at": res.expires_at.isoformat(),
                "resend_available_at": res.resend_available_at.isoformat(),
            },
            status=status.HTTP_200_OK,
        )
