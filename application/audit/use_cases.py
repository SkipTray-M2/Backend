"""Cross-tenant audit log query use cases for SUPER_ADMIN."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from application.ports import AuditLogRepository
from domain.accounts.policies import verify_super_admin_access


class ListProvisioningAuditLogsUseCase:
    def __init__(self, audit_repo: AuditLogRepository) -> None:
        self._audit_repo = audit_repo

    def execute(
        self,
        *,
        actor_role: str,
        tenant_id: UUID | None = None,
        action: str | None = None,
        page: int = 1,
        page_size: int = 25,
        actor_must_change_password: bool = False,
    ) -> dict[str, Any]:
        verify_super_admin_access(
            actor_role,
            must_change_password=actor_must_change_password,
        )
        return self._audit_repo.list_provisioning_logs(
            tenant_id=tenant_id,
            action=action,
            page=max(1, page),
            page_size=max(1, min(page_size, 100)),
        )


class ListSecurityAuditLogsUseCase:
    def __init__(self, audit_repo: AuditLogRepository) -> None:
        self._audit_repo = audit_repo

    def execute(
        self,
        *,
        actor_role: str,
        tenant_id: UUID | None = None,
        canteen_id: UUID | None = None,
        action_type: str | None = None,
        page: int = 1,
        page_size: int = 25,
        actor_must_change_password: bool = False,
    ) -> dict[str, Any]:
        verify_super_admin_access(
            actor_role,
            must_change_password=actor_must_change_password,
        )
        return self._audit_repo.list_security_logs(
            tenant_id=tenant_id,
            canteen_id=canteen_id,
            action_type=action_type,
            page=max(1, page),
            page_size=max(1, min(page_size, 100)),
        )


class ListStrikeAuditLogsUseCase:
    def __init__(self, audit_repo: AuditLogRepository) -> None:
        self._audit_repo = audit_repo

    def execute(
        self,
        *,
        actor_role: str,
        tenant_id: UUID | None = None,
        student_id: UUID | None = None,
        page: int = 1,
        page_size: int = 25,
        actor_must_change_password: bool = False,
    ) -> dict[str, Any]:
        verify_super_admin_access(
            actor_role,
            must_change_password=actor_must_change_password,
        )
        return self._audit_repo.list_strike_logs(
            tenant_id=tenant_id,
            student_id=student_id,
            page=max(1, page),
            page_size=max(1, min(page_size, 100)),
        )
