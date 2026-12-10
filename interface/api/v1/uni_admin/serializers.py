"""DRF serializers for PRD 4B University Governance and /api/v1/accounts/me."""

from __future__ import annotations

from typing import Any

from rest_framework import serializers


class MeSerializer(serializers.Serializer):
    """Serializes the authenticated user profile and resolved tenant_slug."""

    def to_representation(self, instance: Any) -> dict[str, Any]:
        user = instance["user"] if isinstance(instance, dict) else instance
        tenant_data = instance.get("tenant_data") if isinstance(instance, dict) else None
        tenant = getattr(user, "tenant", None)
        if tenant is not None:
            tenant_slug = tenant.get("slug") if isinstance(tenant, dict) else getattr(tenant, "slug", None)
        elif tenant_data is not None:
            tenant_slug = tenant_data.get("slug")
        else:
            tenant_slug = None

        payload: dict[str, Any] = {
            "id": str(user.id),
            "email": user.email,
            "name": user.name,
            "role": user.role,
            "tenant_id": str(user.tenant_id) if getattr(user, "tenant_id", None) else None,
            "tenant_slug": tenant_slug,
            "canteen_id": str(user.canteen_id) if getattr(user, "canteen_id", None) else None,
            "must_change_password": user.must_change_password,
        }
        profile_data = instance.get("profile_data") if isinstance(instance, dict) else None
        if profile_data is not None:
            payload["phone"] = profile_data.get("phone")
        if tenant_data is not None:
            payload["tenant"] = tenant_data
        return payload


class CompletePasswordSetupSerializer(serializers.Serializer):
    new_password = serializers.CharField(min_length=8, write_only=True)


class UpdateProfilePhoneSerializer(serializers.Serializer):
    phone = serializers.CharField(max_length=32, allow_blank=False)


class UpdateUniTenantSettingsSerializer(serializers.Serializer):
    display_name = serializers.CharField(max_length=120)
    logo_url = serializers.CharField(required=False, allow_blank=True, allow_null=True, default="")
    primary_color = serializers.CharField(required=False, default="#1B365D")
    timezone = serializers.CharField(required=False, default="Asia/Kolkata")


class CreateCanteenSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=150)
    code = serializers.CharField(max_length=32, required=False, allow_blank=True, default="")


class UpdateCanteenSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=150, required=False)
    code = serializers.CharField(max_length=32, required=False, allow_blank=True, allow_null=True)
    is_active = serializers.BooleanField(required=False)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        if not attrs:
            raise serializers.ValidationError("Provide at least one canteen field to update.")
        if "code" in attrs and attrs["code"] is None:
            attrs["code"] = ""
        return attrs


class ProvisionCanteenAdminSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=150)
    email = serializers.EmailField(max_length=254)
    password = serializers.CharField(
        min_length=8,
        write_only=True,
        required=False,
        allow_blank=True,
        allow_null=True,
        default=None,
    )
    canteen_id = serializers.UUIDField()


class ResetStudentStrikesSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=500)
