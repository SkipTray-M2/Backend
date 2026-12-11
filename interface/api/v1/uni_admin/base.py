"""Shared base view and helpers for PRD 4B University Governance APIs."""

from __future__ import annotations

from rest_framework.views import APIView

from domain.common.exceptions import (
    NotFoundDomainException,
    TenantAccessDeniedException,
    TenantSuspendedException,
)
from infrastructure.auth.authentication import SupabaseJWTAuthentication
from infrastructure.auth.permissions import (
    IsUniAdmin,
    MustChangePasswordCompleted,
    ResolveTenantPermission,
)
from infrastructure.persistence.repositories import DjangoTenantRepository
from interface.v1.exceptions import v1_exception_handler


def resolve_request_tenant(request) -> dict:
    """Resolve authoritative tenant from authenticated user's profile, rejecting mismatched headers/query."""
    if not ResolveTenantPermission().has_permission(request, None):
        raise TenantAccessDeniedException()
    tenant = DjangoTenantRepository().get_by_id(request.tenant.id)
    if tenant is None:
        raise NotFoundDomainException(
            "University tenant was not found.",
            code="TENANT_NOT_FOUND",
        )
    if not tenant["is_active"]:
        raise TenantSuspendedException()
    return tenant


class BaseAuthenticatedV1APIView(APIView):
    """Base view with SupabaseJWTAuthentication and { error, code } exception mapping."""

    authentication_classes = [SupabaseJWTAuthentication]

    def get_exception_handler(self):
        return v1_exception_handler

    def dispatch(self, request, *args, **kwargs):
        try:
            return super().dispatch(request, *args, **kwargs)
        except Exception as exc:
            return v1_exception_handler(exc, {"view": self, "request": request})


class BaseUniAdminAPIView(BaseAuthenticatedV1APIView):
    """Base view enforcing profile-derived tenant, IsUniAdmin, and MustChangePasswordCompleted."""

    permission_classes = [ResolveTenantPermission, IsUniAdmin, MustChangePasswordCompleted]
