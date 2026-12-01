from rest_framework import generics, status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from payments.permissions import IsAuthorizedRefundAdmin, IsOrderOwnerCustomer
from payments.serializers import (
    InitiatePaymentSerializer,
    PaymentTransactionReceiptSerializer,
    RefundOrderSerializer,
    VerifyPaymentSerializer,
)
from payments.services import (
    initiate_order_payment,
    list_user_payment_history,
    process_order_refund,
    verify_and_capture_payment,
)


class InitiatePaymentView(APIView):
    permission_classes = [IsOrderOwnerCustomer]

    def post(self, request):
        serializer = InitiatePaymentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        payload = initiate_order_payment(
            request=request,
            user=request.user,
            order_id=serializer.validated_data["order_id"],
            provider=serializer.validated_data["provider"],
        )
        return Response(payload, status=status.HTTP_201_CREATED)


class VerifyPaymentView(APIView):
    permission_classes = [IsAuthenticated]
    throttle_scope = "payment"

    def post(self, request):
        serializer = VerifyPaymentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        receipt = verify_and_capture_payment(
            gateway_order_id=serializer.validated_data["gateway_order_id"],
            gateway_payment_id=serializer.validated_data["gateway_payment_id"],
            signature=serializer.validated_data["signature"],
            raw_payload=serializer.validated_data.get("raw_payload"),
            actor=request.user,
            request=request,
        )
        return Response(receipt, status=status.HTTP_200_OK)


class PaymentWebhookView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_scope = "payment"

    def post(self, request):
        serializer = VerifyPaymentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        raw_payload = serializer.validated_data.get("raw_payload") or dict(request.data)
        receipt = verify_and_capture_payment(
            gateway_order_id=serializer.validated_data["gateway_order_id"],
            gateway_payment_id=serializer.validated_data["gateway_payment_id"],
            signature=serializer.validated_data["signature"],
            raw_payload=raw_payload,
        )
        return Response(receipt, status=status.HTTP_200_OK)


class RefundOrderView(APIView):
    permission_classes = [IsAuthorizedRefundAdmin]

    def post(self, request, order_id):
        serializer = RefundOrderSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        refund_data = process_order_refund(
            actor=request.user,
            order_id=order_id,
            reason=serializer.validated_data["reason"],
        )
        return Response(refund_data, status=status.HTTP_200_OK)


class PaymentHistoryListView(generics.ListAPIView):
    permission_classes = [IsAuthenticated]
    serializer_class = PaymentTransactionReceiptSerializer

    def get_queryset(self):
        return list_user_payment_history(request=self.request, user=self.request.user)
