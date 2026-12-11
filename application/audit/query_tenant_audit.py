"""Tenant-scoped audit log query use cases for University Governance (PRD 4B)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from application.ports import AuditLogRepository
from application.tenants.resolve_tenant import verify_tenant_access
from domain.accounts.policies import verify_uni_admin_access
from domain.common.exceptions import ValidationDomainException


class QueryTenantAuditUseCase:
    """Read-only audit queries strictly scoped to resolved_tenant_id."""

    def __init__(self, audit_repo: AuditLogRepository) -> None:
        self._audit_repo = audit_repo

    @staticmethod
    def _validate_pagination(page: int, page_size: int) -> None:
        if page < 1 or page_size < 1 or page_size > 100:
            raise ValidationDomainException("Pagination must satisfy page >= 1 and 1 <= page_size <= 100.")

    def list_provisioning(
        self,
        *,
        actor_role: str | None,
        actor_tenant_id: UUID | None,
        resolved_tenant_id: UUID,
        action: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> dict[str, Any]:
        verify_uni_admin_access(actor_role)
        verify_tenant_access(actor_tenant_id=actor_tenant_id, resolved_tenant_id=resolved_tenant_id)
        self._validate_pagination(page, page_size)
        return self._audit_repo.list_provisioning_logs(
            tenant_id=resolved_tenant_id,
            action=action,
            page=page,
            page_size=page_size,
        )

    def list_strikes(
        self,
        *,
        actor_role: str | None,
        actor_tenant_id: UUID | None,
        resolved_tenant_id: UUID,
        student_id: UUID | None = None,
        query: str | None = None,
        action: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> dict[str, Any]:
        verify_uni_admin_access(actor_role)
        verify_tenant_access(actor_tenant_id=actor_tenant_id, resolved_tenant_id=resolved_tenant_id)
        self._validate_pagination(page, page_size)
        return self._audit_repo.list_strike_logs(
            tenant_id=resolved_tenant_id,
            student_id=student_id,
            query=query,
            action=action,
            page=page,
            page_size=page_size,
        )

    def list_security(
        self,
        *,
        actor_role: str | None,
        actor_tenant_id: UUID | None,
        resolved_tenant_id: UUID,
        canteen_id: UUID | None = None,
        action_type: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> dict[str, Any]:
        verify_uni_admin_access(actor_role)
        verify_tenant_access(actor_tenant_id=actor_tenant_id, resolved_tenant_id=resolved_tenant_id)
        self._validate_pagination(page, page_size)
        return self._audit_repo.list_security_logs(
            tenant_id=resolved_tenant_id,
            canteen_id=canteen_id,
            action_type=action_type,
            page=page,
            page_size=page_size,
        )
