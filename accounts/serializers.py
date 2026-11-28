from rest_framework import serializers
from accounts.models import AdminProvisioningAuditLog, User, UserRole


class TenantSummarySerializer(serializers.Serializer):
    id = serializers.UUIDField(read_only=True)
    name = serializers.CharField(read_only=True)
    slug = serializers.SlugField(read_only=True)


class UserProfileSerializer(serializers.ModelSerializer):
    tenant = TenantSummarySerializer(read_only=True)
    is_suspended = serializers.BooleanField(read_only=True)

    class Meta:
        model = User
        fields = [
            "id",
            "email",
            "full_name",
            "role",
            "tenant",
            "canteen_id",
            "strike_count",
            "suspended_until",
            "is_suspended",
            "is_active",
            "date_joined",
        ]
        read_only_fields = fields


class CampusRegisterSerializer(serializers.Serializer):
    email = serializers.EmailField()
    password = serializers.CharField(write_only=True, min_length=8)
    full_name = serializers.CharField(max_length=150)
    role = serializers.ChoiceField(
        choices=UserRole.choices,
        default=UserRole.STUDENT,
    )


class TenantLoginSerializer(serializers.Serializer):
    email = serializers.EmailField()
    password = serializers.CharField(write_only=True)


class ProvisionAdminSerializer(serializers.Serializer):
    email = serializers.EmailField()
    password = serializers.CharField(write_only=True, min_length=8)
    full_name = serializers.CharField(max_length=150)
    role = serializers.ChoiceField(choices=UserRole.choices)
    canteen_id = serializers.UUIDField(required=False, allow_null=True, default=None)


class AdminProvisioningAuditLogSerializer(serializers.ModelSerializer):
    actor_email = serializers.EmailField(source="actor.email", read_only=True)
    target_email = serializers.EmailField(source="target_user.email", read_only=True)

    class Meta:
        model = AdminProvisioningAuditLog
        fields = [
            "id",
            "actor_email",
            "target_email",
            "tenant",
            "assigned_role",
            "canteen_id",
            "created_at",
        ]
        read_only_fields = fields


class SuspendUserSerializer(serializers.Serializer):
    suspended_until = serializers.DateTimeField(required=False, allow_null=True, default=None)