from rest_framework import serializers

from pickups.models import PickupAuditLog, PickupToken


class IssuePickupTokenRequestSerializer(serializers.Serializer):
    ttl_minutes = serializers.IntegerField(min_value=1, max_value=240, default=30, required=False)


class VerifyPickupTokenRequestSerializer(serializers.Serializer):
    canteen_id = serializers.UUIDField(required=True)
    otp_code = serializers.CharField(max_length=6, required=False, allow_blank=True, default="")
    qr_payload = serializers.CharField(max_length=128, required=False, allow_blank=True, default="")

    def validate(self, attrs):
        otp_code = (attrs.get("otp_code") or "").strip()
        qr_payload = (attrs.get("qr_payload") or "").strip()
        if not otp_code and not qr_payload:
            raise serializers.ValidationError(
                "Either 'otp_code' or 'qr_payload' must be provided."
            )
        attrs["otp_code"] = otp_code
        attrs["qr_payload"] = qr_payload
        return attrs


class PickupTokenSerializer(serializers.ModelSerializer):
    order_number = serializers.CharField(source="order.order_number", read_only=True)
    order_status = serializers.CharField(source="order.status", read_only=True)
    customer_id = serializers.UUIDField(source="order.customer_id", read_only=True)
    customer_name = serializers.CharField(source="order.customer.full_name", read_only=True)
    canteen_name = serializers.CharField(source="canteen.name", read_only=True)

    class Meta:
        model = PickupToken
        fields = [
            "id",
            "tenant",
            "canteen",
            "canteen_name",
            "order",
            "order_number",
            "order_status",
            "customer_id",
            "customer_name",
            "otp_code",
            "qr_payload",
            "status",
            "expires_at",
            "verified_at",
            "verified_by",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class PickupAuditLogSerializer(serializers.ModelSerializer):
    class Meta:
        model = PickupAuditLog
        fields = [
            "id",
            "tenant",
            "pickup_token",
            "actor",
            "action",
            "notes",
            "created_at",
        ]
        read_only_fields = fields