"""Views for UNI_ADMIN bulk student CSV template download and import."""

from __future__ import annotations

import json
from uuid import UUID

from django.http import HttpResponse
from rest_framework import status
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.renderers import BaseRenderer, JSONRenderer
from rest_framework.response import Response

from application.accounts.provision_students_csv import BulkImportStudentsCommand
from application.tenants.resolve_tenant import verify_tenant_access
from domain.accounts.policies import MAX_STUDENT_CSV_BYTES
from domain.common.exceptions import (
    TenantAccessDeniedException,
    ValidationDomainException,
)
from interface.api.v1.uni_admin.base import BaseUniAdminAPIView, resolve_request_tenant
from interface.v1 import container as v1_container
from interface.v1.views import _client_ip

_HTTP_207_MULTI_STATUS = getattr(status, "HTTP_207_MULTI_STATUS", 207)


class _PassThroughCSVRenderer(BaseRenderer):
    media_type = "text/csv"
    format = "csv"
    charset = "utf-8"

    def render(self, data, accepted_media_type=None, renderer_context=None):
        if isinstance(data, (dict, list)):
            return json.dumps(data).encode("utf-8")
        return data


def _assert_strict_tenant_scope(request) -> None:
    """Reject any explicit tenant header/query mismatch while keeping request.user.tenant_id authoritative."""
    header_tid = request.headers.get("X-Tenant-ID")
    if header_tid:
        try:
            if UUID(header_tid.strip()) != request.user.tenant_id:
                raise TenantAccessDeniedException()
        except ValueError as exc:
            raise TenantAccessDeniedException() from exc
    if request.headers.get("X-Tenant-Slug") or request.GET.get("tenant"):
        resolved = resolve_request_tenant(request)
        verify_tenant_access(
            actor_tenant_id=request.user.tenant_id,
            resolved_tenant_id=resolved["id"],
        )


class StudentProvisioningTemplateView(BaseUniAdminAPIView):
    """GET /api/v1/uni-admin/students/provisioning/template/."""

    renderer_classes = (JSONRenderer, _PassThroughCSVRenderer)

    def get(self, request):
        _assert_strict_tenant_scope(request)
        template = v1_container.build_use_cases()["uni_student_provisioning_template"].execute(
            actor_role=request.user.role,
            actor_tenant_id=request.user.tenant_id,
        )
        response = HttpResponse(template["content"], content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="{template["filename"]}"'
        return response


class StudentProvisioningImportView(BaseUniAdminAPIView):
    """POST /api/v1/uni-admin/students/provisioning/import/."""

    parser_classes = (MultiPartParser, FormParser)

    def post(self, request):
        _assert_strict_tenant_scope(request)
        files = request.FILES.getlist("file")
        if not files:
            raise ValidationDomainException(
                "CSV file is required under the 'file' field.",
                code="MISSING_CSV_FILE",
            )
        if len(files) > 1:
            raise ValidationDomainException(
                "Upload a single CSV file under the 'file' field.",
                code="MULTIPLE_FILES_NOT_ALLOWED",
            )

        uploaded_file = files[0]
        if uploaded_file.size is not None and uploaded_file.size > MAX_STUDENT_CSV_BYTES:
            raise ValidationDomainException(
                "CSV file exceeds the 5 MB upload limit.",
                code="CSV_TOO_LARGE",
            )

        raw_bytes = uploaded_file.read()
        cmd = BulkImportStudentsCommand(
            actor_id=request.user.id,
            actor_role=request.user.role,
            actor_tenant_id=request.user.tenant_id,
            csv_content=raw_bytes,
            ip_address=_client_ip(request),
        )
        result = v1_container.build_use_cases()["uni_bulk_import_students"].execute(cmd)
        http_status = (
            _HTTP_207_MULTI_STATUS
            if result["failed_count"] > 0
            else status.HTTP_200_OK
        )
        return Response(result, status=http_status)
