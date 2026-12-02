"""Shared base view and helpers for PRD 4B University Governance APIs."""

from __future__ import annotations

from rest_framework.views import APIView

from application.tenants.resolve_tenant import ResolveTenantUseCase
from infrastructure.auth.authentication import SupabaseJWTAuthentication
from infrastructure.auth.permissions import IsUniAdmin, MustChangePasswordCompleted
from infrastructure.persistence.repositories import DjangoTenantRepository
from interface.v1.exceptions import v1_exception_handler


def resolve_request_tenant(request) -> dict:
    uc = ResolveTenantUseCase(DjangoTenantRepository())
    return uc.execute(
        header_slug=request.headers.get("X-Tenant-Slug"),
        query_slug=request.GET.get("tenant"),
        host=request.get_host(),
    )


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
    """Base view enforcing IsUniAdmin and MustChangePasswordCompleted."""

    permission_classes = [IsUniAdmin, MustChangePasswordCompleted]
