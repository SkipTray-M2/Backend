from rest_framework import serializers

from payments.models import PaymentProvider, PaymentTransaction, RefundRecord


class InitiatePaymentSerializer(serializers.Serializer):
    order_id = serializers.UUIDField()
    provider = serializers.ChoiceField(
        choices=PaymentProvider.choices,
        default=PaymentProvider.RAZORPAY,
        required=False,
    )


class VerifyPaymentSerializer(serializers.Serializer):
    gateway_order_id = serializers.CharField(max_length=120)
    gateway_payment_id = serializers.CharField(max_length=120)
    signature = serializers.CharField(
        max_length=256,
        required=False,
        allow_blank=True,
        default="",
    )
    raw_payload = serializers.JSONField(required=False, default=dict)


class RefundOrderSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=255)


class RefundRecordSerializer(serializers.ModelSerializer):
    class Meta:
        model = RefundRecord
        fields = ("id", "amount", "reason", "gateway_refund_id", "created_at")


class PaymentTransactionReceiptSerializer(serializers.ModelSerializer):
    order_number = serializers.CharField(source="order.order_number", read_only=True)
    order_status = serializers.CharField(source="order.status", read_only=True)
    pickup_token = serializers.CharField(source="order.pickup_token", read_only=True)
    refund = RefundRecordSerializer(read_only=True)

    class Meta:
        model = PaymentTransaction
        fields = (
            "id",
            "order",
            "order_number",
            "order_status",
            "pickup_token",
            "provider",
            "gateway_order_id",
            "gateway_payment_id",
            "amount",
            "currency",
            "status",
            "refund",
            "created_at",
            "updated_at",
        )
