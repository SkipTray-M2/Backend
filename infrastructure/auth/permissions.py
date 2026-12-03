"""DRF permission classes for PRD 5B, PRD 1B (Consumer), and PRD 3B (Canteen Admin)."""

from __future__ import annotations

from uuid import UUID

from rest_framework.permissions import BasePermission

from domain.accounts.policies import CANTEEN_ADMIN_ROLE, CONSUMER_ROLES, SUPER_ADMIN_ROLE
from infrastructure.persistence.models import PublicTenant


class IsSuperAdmin(BasePermission):
    message = "Platform access restricted to SUPER_ADMIN."

    def has_permission(self, request, view) -> bool:
        user = getattr(request, "user", None)
        return bool(
            user
            and getattr(user, "is_authenticated", False)
            and getattr(user, "role", None) == SUPER_ADMIN_ROLE
        )


class ResolveTenantPermission(BasePermission):
    """Binds request.tenant from user.tenant_id and validates optional X-Tenant-ID / X-Tenant-Slug headers."""

    message = "Valid active university tenant context is required."

    def has_permission(self, request, view) -> bool:
        user = getattr(request, "user", None)
        if not user or not getattr(user, "is_authenticated", False):
            return False
        tenant_id = getattr(user, "tenant_id", None)
        if tenant_id is None:
            return False

        tenant = PublicTenant.objects.filter(id=tenant_id, is_active=True).first()
        if tenant is None:
            return False

        header_tid = request.headers.get("X-Tenant-ID")
        if header_tid:
            try:
                if UUID(header_tid.strip()) != tenant.id:
                    return False
            except ValueError:
                return False

        header_slug = request.headers.get("X-Tenant-Slug")
        if header_slug and header_slug.strip().lower() != tenant.slug:
            return False

        request.tenant = tenant
        return True


class HasCompletedPasswordSetup(BasePermission):
    message = "Password setup must be completed before accessing this resource."

    def has_permission(self, request, view) -> bool:
        user = getattr(request, "user", None)
        return bool(
            user
            and getattr(user, "is_authenticated", False)
            and not getattr(user, "must_change_password", False)
        )


class IsStudentOrTeacher(BasePermission):
    message = "Consumer access restricted to STUDENT or TEACHER."

    def has_permission(self, request, view) -> bool:
        user = getattr(request, "user", None)
        return bool(
            user
            and getattr(user, "is_authenticated", False)
            and getattr(user, "role", None) in CONSUMER_ROLES
        )


class IsCanteenAdmin(BasePermission):
    message = "Canteen administration access restricted to assigned CANTEEN_ADMIN."

    def has_permission(self, request, view) -> bool:
        user = getattr(request, "user", None)
        if not user or not getattr(user, "is_authenticated", False):
            return False
        if getattr(user, "role", None) != CANTEEN_ADMIN_ROLE:
            return False
        actor_canteen_id = getattr(user, "canteen_id", None)
        if actor_canteen_id is None:
            return False

        kwargs = getattr(view, "kwargs", {}) or {}
        target_canteen_raw = kwargs.get("canteen_id")
        if target_canteen_raw is not None:
            try:
                if UUID(str(target_canteen_raw)) != actor_canteen_id:
                    return False
            except ValueError:
                return False
        return True
