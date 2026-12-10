"""Request serializers for payment-intent creation."""

from __future__ import annotations

from rest_framework import serializers


class PaymentIntentItemSerializer(serializers.Serializer):
    menu_item_id = serializers.UUIDField()
    quantity = serializers.IntegerField(min_value=1)


class CreatePaymentIntentSerializer(serializers.Serializer):
    canteen_id = serializers.UUIDField()
    pickup_slot = serializers.CharField(max_length=64)
    provider = serializers.ChoiceField(
        choices=["ZOHO_PAY"],
        required=False,
        default="ZOHO_PAY",
    )
    items = PaymentIntentItemSerializer(many=True, allow_empty=False)
