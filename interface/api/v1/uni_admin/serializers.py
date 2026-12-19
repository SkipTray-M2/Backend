"""DRF serializers for PRD 4B University Governance and /api/v1/accounts/me."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from rest_framework import serializers


def _format_utc_iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        utc_dt = value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
        return utc_dt.isoformat()
    return str(value)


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
            "phone_number": getattr(user, "phone_number", None),
            "role": user.role,
            "tenant_id": str(user.tenant_id) if getattr(user, "tenant_id", None) else None,
            "tenant_slug": tenant_slug,
            "canteen_id": str(user.canteen_id) if getattr(user, "canteen_id", None) else None,
            "must_change_password": user.must_change_password,
            "guest_expires_at": _format_utc_iso(getattr(user, "guest_expires_at", None)),
        }
        if tenant_data is not None:
            payload["tenant"] = tenant_data
        return payload


class CompletePasswordSetupSerializer(serializers.Serializer):
    new_password = serializers.CharField(min_length=8, write_only=True)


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


class _StrictStringOrNullField(serializers.CharField):
    """String field that accepts None/blank without coercing non-string JSON scalars."""

    def to_internal_value(self, data):
        if data is not None and not isinstance(data, str):
            self.fail("invalid")
        return super().to_internal_value(data)


class ProvisionUniUserSerializer(serializers.Serializer):
    email = serializers.EmailField(max_length=254)
    name = serializers.CharField(max_length=150, required=False, allow_blank=True, default="")
    first_name = serializers.CharField(max_length=75, required=False, allow_blank=True, default="")
    last_name = serializers.CharField(max_length=75, required=False, allow_blank=True, default="")
    username = serializers.CharField(max_length=64, required=False, allow_blank=True, default="")
    role = serializers.CharField(max_length=32, required=False, default="STUDENT")
    guest_expires_at = _StrictStringOrNullField(
        required=False,
        allow_blank=True,
        allow_null=True,
        default=None,
    )
    id_number = serializers.CharField(
        max_length=64,
        required=False,
        allow_blank=True,
        allow_null=True,
        default=None,
    )
    department = serializers.CharField(
        max_length=120,
        required=False,
        allow_blank=True,
        allow_null=True,
        default=None,
    )
    phone_number = serializers.CharField(
        max_length=32,
        required=False,
        allow_blank=True,
        allow_null=True,
        default=None,
    )

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        resolved_name = (attrs.get("name") or "").strip()
        first = (attrs.pop("first_name", "") or "").strip()
        last = (attrs.pop("last_name", "") or "").strip()
        username = (attrs.pop("username", "") or "").strip()

        if not resolved_name:
            resolved_name = " ".join(part for part in (first, last) if part).strip()
        if not resolved_name:
            resolved_name = username
        if not resolved_name:
            raise serializers.ValidationError(
                {"name": ["Provide name (or first_name/last_name or username)."]}
            )

        attrs["name"] = resolved_name
        if not (attrs.get("id_number") or "").strip() and username:
            attrs["id_number"] = username
        attrs["role"] = (attrs.get("role") or "").strip().upper()
        return attrs


class MobileLoginSerializer(serializers.Serializer):
    email = serializers.EmailField(max_length=254)
    password = serializers.CharField(write_only=True, allow_blank=False, trim_whitespace=False)


class RefreshTokenSerializer(serializers.Serializer):
    refresh_token = serializers.CharField(write_only=True, allow_blank=False, trim_whitespace=True)
