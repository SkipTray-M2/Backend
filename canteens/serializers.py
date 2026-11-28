from rest_framework import serializers
from accounts.models import AdminProvisioningAuditLog, User
from canteens.models import Canteen
from tenants.models import Tenant, TenantSettings


class TenantSettingsSerializer(serializers.ModelSerializer):
    class Meta:
        model = TenantSettings
        fields = [
            "id",
            "display_name",
            "logo_url",
            "primary_color",
            "timezone",
        ]
        read_only_fields = fields


class TenantDetailSerializer(serializers.ModelSerializer):
    settings = TenantSettingsSerializer(read_only=True)

    class Meta:
        model = Tenant
        fields = [
            "id",
            "name",
            "slug",
            "is_active",
            "created_at",
            "updated_at",
            "settings",
        ]
        read_only_fields = fields


class CreateUniversityTenantSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=150)
    slug = serializers.CharField(max_length=80)
    display_name = serializers.CharField(max_length=150)
    logo_url = serializers.URLField(required=False, allow_blank=True, default="")
    primary_color = serializers.CharField(max_length=7, required=False, default="#1B365D")
    timezone = serializers.CharField(max_length=64, required=False, default="Asia/Kolkata")


class UpdateTenantBrandingSerializer(serializers.Serializer):
    tenant_slug = serializers.CharField(max_length=80, required=False, write_only=True)
    display_name = serializers.CharField(max_length=150, required=False)
    logo_url = serializers.URLField(required=False, allow_blank=True)
    primary_color = serializers.CharField(max_length=7, required=False)
    timezone = serializers.CharField(max_length=64, required=False)


class CanteenSerializer(serializers.ModelSerializer):
    tenant_id = serializers.UUIDField(read_only=True)

    class Meta:
        model = Canteen
        fields = [
            "id",
            "tenant_id",
            "name",
            "location_block",
            "is_open",
            "opening_time",
            "closing_time",
            "prep_buffer_minutes",
            "is_active",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class CreateCanteenSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=150)
    location_block = serializers.CharField(max_length=150, required=False, allow_blank=True, default="")
    opening_time = serializers.TimeField()
    closing_time = serializers.TimeField()
    prep_buffer_minutes = serializers.IntegerField(required=False, default=10, min_value=0)


class UpdateCanteenSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=150, required=False)
    location_block = serializers.CharField(max_length=150, required=False, allow_blank=True)
    opening_time = serializers.TimeField(required=False)
    closing_time = serializers.TimeField(required=False)
    prep_buffer_minutes = serializers.IntegerField(required=False, min_value=0)
    is_open = serializers.BooleanField(required=False)
    is_active = serializers.BooleanField(required=False)


class ToggleCanteenStatusSerializer(serializers.Serializer):
    is_open = serializers.BooleanField()


class AssignCanteenAdminSerializer(serializers.Serializer):
    target_user_id = serializers.UUIDField()


class AssignedAdminSummarySerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = [
            "id",
            "email",
            "full_name",
            "role",
            "tenant_id",
            "canteen_id",
        ]
        read_only_fields = fields


class CanteenAdminAuditLogSerializer(serializers.ModelSerializer):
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
