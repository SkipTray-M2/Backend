"""Tenant-scoped audit log views supporting both SUPER_ADMIN (5B) and UNI_ADMIN (4B)."""

from __future__ import annotations

from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from domain.accounts.policies import SUPER_ADMIN_ROLE, UNI_ADMIN_ROLE
from domain.common.exceptions import ForbiddenDomainException, PasswordSetupRequiredException
from interface.api.v1.uni_admin.base import (
    BaseAuthenticatedV1APIView,
    BaseUniAdminAPIView,
    resolve_request_tenant,
)
from interface.v1.container import build_use_cases
from interface.v1.views import _parse_int, _parse_optional_uuid


def _enforce_uni_admin_password_setup(user) -> None:
    if getattr(user, "must_change_password", False):
        raise PasswordSetupRequiredException()


def _assert_no_cross_tenant_query(request, resolved_tenant_id) -> None:
    requested_tid = _parse_optional_uuid(request.GET.get("tenant_id"), "tenant_id")
    if requested_tid is not None and requested_tid != resolved_tenant_id:
        raise ForbiddenDomainException("Cross-tenant audit queries are restricted to SUPER_ADMIN.")


class UnifiedProvisioningAuditView(BaseAuthenticatedV1APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        page = _parse_int(request.GET.get("page"), 1, "page")
        page_size = _parse_int(request.GET.get("page_size"), 20, "page_size")
        action = request.GET.get("action")
        use_cases = build_use_cases()

        if request.user.role == SUPER_ADMIN_ROLE:
            must_change = bool(getattr(request.user, "must_change_password", False))
            if must_change:
                raise ForbiddenDomainException("Platform access restricted to SUPER_ADMIN.")
            data = use_cases["list_provisioning_audit"].execute(
                actor_role=request.user.role,
                tenant_id=_parse_optional_uuid(request.GET.get("tenant_id"), "tenant_id"),
                action=action,
                page=page,
                page_size=page_size,
                actor_must_change_password=must_change,
            )
            return Response(data, status=status.HTTP_200_OK)

        if request.user.role == UNI_ADMIN_ROLE:
            _enforce_uni_admin_password_setup(request.user)
            tenant = resolve_request_tenant(request)
            _assert_no_cross_tenant_query(request, tenant["id"])
            data = use_cases["uni_query_audit"].list_provisioning(
                actor_role=request.user.role,
                actor_tenant_id=request.user.tenant_id,
                resolved_tenant_id=tenant["id"],
                action=action,
                page=page,
                page_size=page_size,
            )
            return Response(data, status=status.HTTP_200_OK)

        raise ForbiddenDomainException("Audit log access restricted to SUPER_ADMIN or UNI_ADMIN.")


class UniStrikeAuditView(BaseUniAdminAPIView):
    def get(self, request):
        tenant = resolve_request_tenant(request)
        _assert_no_cross_tenant_query(request, tenant["id"])
        page = _parse_int(request.GET.get("page"), 1, "page")
        page_size = _parse_int(request.GET.get("page_size"), 20, "page_size")
        student_id = _parse_optional_uuid(request.GET.get("student_id"), "student_id")
        query = request.GET.get("q")
        action = request.GET.get("action")
        data = build_use_cases()["uni_query_audit"].list_strikes(
            actor_role=request.user.role,
            actor_tenant_id=request.user.tenant_id,
            resolved_tenant_id=tenant["id"],
            student_id=student_id,
            query=query,
            action=action,
            page=page,
            page_size=page_size,
        )
        return Response(data, status=status.HTTP_200_OK)


class UnifiedSecurityAuditView(BaseAuthenticatedV1APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        page = _parse_int(request.GET.get("page"), 1, "page")
        page_size = _parse_int(request.GET.get("page_size"), 20, "page_size")
        canteen_id = _parse_optional_uuid(request.GET.get("canteen_id"), "canteen_id")
        action_type = request.GET.get("action_type")
        use_cases = build_use_cases()

        if request.user.role == SUPER_ADMIN_ROLE:
            must_change = bool(getattr(request.user, "must_change_password", False))
            if must_change:
                raise ForbiddenDomainException("Platform access restricted to SUPER_ADMIN.")
            data = use_cases["list_security_audit"].execute(
                actor_role=request.user.role,
                tenant_id=_parse_optional_uuid(request.GET.get("tenant_id"), "tenant_id"),
                canteen_id=canteen_id,
                action_type=action_type,
                page=page,
                page_size=page_size,
                actor_must_change_password=must_change,
            )
            return Response(data, status=status.HTTP_200_OK)

        if request.user.role == UNI_ADMIN_ROLE:
            _enforce_uni_admin_password_setup(request.user)
            tenant = resolve_request_tenant(request)
            _assert_no_cross_tenant_query(request, tenant["id"])
            data = use_cases["uni_query_audit"].list_security(
                actor_role=request.user.role,
                actor_tenant_id=request.user.tenant_id,
                resolved_tenant_id=tenant["id"],
                canteen_id=canteen_id,
                action_type=action_type,
                page=page,
                page_size=page_size,
            )
            return Response(data, status=status.HTTP_200_OK)

        raise ForbiddenDomainException("Audit log access restricted to SUPER_ADMIN or UNI_ADMIN.")
