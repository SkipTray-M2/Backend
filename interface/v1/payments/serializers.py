"""DRF serializers for payment intent creation and status APIs (PRD 6B - BE 1)."""

from __future__ import annotations

from rest_framework import serializers


class PaymentIntentItemSerializer(serializers.Serializer):
    """Line item in a checkout payment intent request."""

    menu_item_id = serializers.UUIDField()
    quantity = serializers.IntegerField(min_value=1)


class CreatePaymentIntentSerializer(serializers.Serializer):
    """Request payload validator for POST /api/v1/payments/intents."""

    canteen_id = serializers.UUIDField()
    pickup_slot = serializers.CharField(max_length=64)
    provider = serializers.ChoiceField(
        choices=["ZOHO_PAY"],
        required=False,
        default="ZOHO_PAY",
    )
    customer_phone = serializers.CharField(
        max_length=20,
        required=False,
        default="9999999999",
        allow_blank=False,
    )
    is_takeaway = serializers.BooleanField(required=False, default=False)
    items = PaymentIntentItemSerializer(many=True, allow_empty=False)
