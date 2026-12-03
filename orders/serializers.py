from rest_framework import serializers

from canteens.models import MenuItem
from orders.models import Order


class OrderStatusTransitionSerializer(serializers.Serializer):
    status = serializers.CharField(max_length=20)
    cancellation_reason = serializers.CharField(required=False, allow_blank=True, default="")


class BatchPrepareSerializer(serializers.Serializer):
    order_ids = serializers.ListField(
        child=serializers.UUIDField(),
        allow_empty=False,
    )


class BroadcastDelaySerializer(serializers.Serializer):
    slot_label = serializers.CharField(max_length=64)
    delay_minutes = serializers.IntegerField(min_value=1)
    reason = serializers.CharField(max_length=255)


class VerifyPickupSerializer(serializers.Serializer):
    order_id = serializers.UUIDField()
    otp_code = serializers.CharField(max_length=12)


class ReasonSerializer(serializers.Serializer):
    reason = serializers.CharField(allow_blank=True, default="")


class TagSpecialSerializer(serializers.Serializer):
    is_special = serializers.BooleanField()
    special_tag = serializers.CharField(required=False, allow_blank=True, allow_null=True, max_length=64)
    special_expires_at = serializers.DateTimeField(required=False, allow_null=True)


class ToggleSoldOutSerializer(serializers.Serializer):
    is_sold_out = serializers.BooleanField()


class OrderSummarySerializer(serializers.ModelSerializer):
    class Meta:
        model = Order
        fields = [
            "id",
            "tenant_id",
            "canteen_id",
            "user_id",
            "status",
            "slot_label",
            "target_ready_by_time",
            "total_amount",
            "cancellation_reason",
            "accepted_at",
            "preparation_started_at",
            "ready_at",
            "collected_at",
            "otp_used_at",
            "created_at",
            "updated_at",
        ]


class MenuItemStatusSerializer(serializers.ModelSerializer):
    class Meta:
        model = MenuItem
        fields = [
            "id",
            "canteen_id",
            "name",
            "is_sold_out",
            "is_special",
            "special_tag",
            "special_expires_at",
            "updated_at",
        ]
