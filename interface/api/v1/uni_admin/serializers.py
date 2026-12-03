"""DRF input serializers for PRD 4B University Governance endpoints."""

from __future__ import annotations

from rest_framework import serializers


class CompletePasswordSetupSerializer(serializers.Serializer):
    new_password = serializers.CharField(min_length=8, write_only=True)


class UpdateUniTenantSettingsSerializer(serializers.Serializer):
    display_name = serializers.CharField(max_length=120)
    logo_url = serializers.CharField(required=False, allow_blank=True, default="")
    primary_color = serializers.CharField(required=False, default="#1B365D")
    timezone = serializers.CharField(required=False, default="Asia/Kolkata")


class CreateCanteenSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=150)
    code = serializers.CharField(max_length=32, required=False, allow_blank=True, default="")


class ProvisionCanteenAdminSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=150)
    email = serializers.EmailField(max_length=254)
    password = serializers.CharField(min_length=8, write_only=True)
    canteen_id = serializers.UUIDField()


class ResetStudentStrikesSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=500)
