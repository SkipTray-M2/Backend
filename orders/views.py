from uuid import UUID

from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from orders.domain.exceptions import OrderDomainException
from orders.permissions import IsCanteenAdminOnly, IsKitchenStaffOrCanteenAdmin
from orders.serializers import (
    BatchPrepareSerializer,
    BroadcastDelaySerializer,
    MenuItemStatusSerializer,
    OrderStatusTransitionSerializer,
    OrderSummarySerializer,
    ReasonSerializer,
    TagSpecialSerializer,
    ToggleSoldOutSerializer,
    VerifyPickupSerializer,
)
from orders.services import (
    batch_prepare_orders,
    broadcast_prep_delay_alert,
    get_kitchen_queue,
    manual_collection_override,
    reset_otp_attempts,
    tag_item_as_special,
    toggle_item_sold_out,
    transition_order_status,
    verify_pickup_otp,
)


def _domain_error_response(exc: OrderDomainException) -> Response:
    return Response(
        {"detail": exc.message, "code": exc.code},
        status=exc.status_code,
    )


class KitchenQueueView(APIView):
    permission_classes = [IsKitchenStaffOrCanteenAdmin]

    def get(self, request):
        try:
            data = get_kitchen_queue(actor=request.user)
            return Response(data, status=status.HTTP_200_OK)
        except OrderDomainException as exc:
            return _domain_error_response(exc)


class OrderStatusTransitionView(APIView):
    permission_classes = [IsKitchenStaffOrCanteenAdmin]

    def patch(self, request, order_id: UUID):
        serializer = OrderStatusTransitionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            order = transition_order_status(
                actor=request.user,
                order_id=order_id,
                target_status=serializer.validated_data["status"],
                cancellation_reason=serializer.validated_data.get("cancellation_reason", ""),
            )
            return Response(OrderSummarySerializer(order).data, status=status.HTTP_200_OK)
        except OrderDomainException as exc:
            return _domain_error_response(exc)


class BatchPrepareOrdersView(APIView):
    permission_classes = [IsKitchenStaffOrCanteenAdmin]

    def post(self, request):
        serializer = BatchPrepareSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            orders = batch_prepare_orders(
                actor=request.user,
                order_ids=serializer.validated_data["order_ids"],
            )
            return Response(
                {"orders": OrderSummarySerializer(orders, many=True).data},
                status=status.HTTP_200_OK,
            )
        except OrderDomainException as exc:
            return _domain_error_response(exc)


class BroadcastDelayAlertView(APIView):
    permission_classes = [IsKitchenStaffOrCanteenAdmin]

    def post(self, request):
        serializer = BroadcastDelaySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            count = broadcast_prep_delay_alert(
                actor=request.user,
                **serializer.validated_data,
            )
            return Response({"affected_orders_count": count}, status=status.HTTP_200_OK)
        except OrderDomainException as exc:
            return _domain_error_response(exc)


class VerifyPickupOTPView(APIView):
    permission_classes = [IsKitchenStaffOrCanteenAdmin]

    def post(self, request):
        serializer = VerifyPickupSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            order = verify_pickup_otp(
                actor=request.user,
                order_id=serializer.validated_data["order_id"],
                otp_code=serializer.validated_data["otp_code"],
            )
            return Response(OrderSummarySerializer(order).data, status=status.HTTP_200_OK)
        except OrderDomainException as exc:
            return _domain_error_response(exc)


class ResetOTPAttemptsView(APIView):
    permission_classes = [IsCanteenAdminOnly]

    def post(self, request, order_id: UUID):
        serializer = ReasonSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            challenge = reset_otp_attempts(
                actor=request.user,
                order_id=order_id,
                reason=serializer.validated_data.get("reason", ""),
            )
            return Response(
                {
                    "order_id": str(order_id),
                    "status": challenge.status,
                    "attempts": challenge.attempts,
                },
                status=status.HTTP_200_OK,
            )
        except OrderDomainException as exc:
            return _domain_error_response(exc)


class ManualCollectionOverrideView(APIView):
    permission_classes = [IsKitchenStaffOrCanteenAdmin]

    def post(self, request, order_id: UUID):
        serializer = ReasonSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            order = manual_collection_override(
                actor=request.user,
                order_id=order_id,
                reason=serializer.validated_data.get("reason", ""),
            )
            return Response(OrderSummarySerializer(order).data, status=status.HTTP_200_OK)
        except OrderDomainException as exc:
            return _domain_error_response(exc)


class TagItemAsSpecialView(APIView):
    permission_classes = [IsKitchenStaffOrCanteenAdmin]

    def patch(self, request, item_id: UUID):
        serializer = TagSpecialSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            item = tag_item_as_special(
                actor=request.user,
                item_id=item_id,
                is_special=serializer.validated_data["is_special"],
                special_tag=serializer.validated_data.get("special_tag"),
                special_expires_at=serializer.validated_data.get("special_expires_at"),
            )
            return Response(MenuItemStatusSerializer(item).data, status=status.HTTP_200_OK)
        except OrderDomainException as exc:
            return _domain_error_response(exc)


class ToggleItemSoldOutView(APIView):
    permission_classes = [IsKitchenStaffOrCanteenAdmin]

    def patch(self, request, item_id: UUID):
        serializer = ToggleSoldOutSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            item = toggle_item_sold_out(
                actor=request.user,
                item_id=item_id,
                is_sold_out=serializer.validated_data["is_sold_out"],
            )
            return Response(MenuItemStatusSerializer(item).data, status=status.HTTP_200_OK)
        except OrderDomainException as exc:
            return _domain_error_response(exc)
