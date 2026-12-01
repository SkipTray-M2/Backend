"""DRF input serializers for PRD 5B endpoints."""

from __future__ import annotations

from rest_framework import serializers


class CreateTenantSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=150)
    slug = serializers.CharField(max_length=40)
    display_name = serializers.CharField(max_length=150)
    logo_url = serializers.CharField(required=False, allow_blank=True, default="")
    primary_color = serializers.CharField(required=False, default="#1B365D")
    timezone = serializers.CharField(required=False, default="Asia/Kolkata")


class UpdateTenantSettingsSerializer(serializers.Serializer):
    display_name = serializers.CharField(max_length=150)
    logo_url = serializers.CharField(required=False, allow_blank=True, default="")
    primary_color = serializers.CharField(required=False, default="#1B365D")
    timezone = serializers.CharField(required=False, default="Asia/Kolkata")


class ToggleTenantStatusSerializer(serializers.Serializer):
    is_active = serializers.BooleanField()


class ProvisionUniAdminSerializer(serializers.Serializer):
    tenant_id = serializers.UUIDField()
    name = serializers.CharField(max_length=150)
    email = serializers.EmailField(max_length=254)
    password = serializers.CharField(min_length=8, write_only=True)
