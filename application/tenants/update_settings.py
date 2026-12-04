"""Use case for University Admin tenant branding/settings updates (PRD 4B)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable
from uuid import UUID

from application.common.uow import UnitOfWork
from application.ports import AuditLogRepository, TenantRepository
from application.tenants.resolve_tenant import verify_tenant_access
from domain.accounts.policies import verify_uni_admin_access
from domain.common.exceptions import NotFoundDomainException
from domain.tenants.settings_vo import TenantSettingsVO


@dataclass(frozen=True)
class UpdateUniTenantSettingsCommand:
    actor_id: UUID
    actor_role: str | None
    actor_tenant_id: UUID | None
    resolved_tenant_id: UUID
    display_name: str
    logo_url: str = ""
    primary_color: str = "#1B365D"
    timezone: str = "Asia/Kolkata"
    ip_address: str | None = None


class UpdateTenantSettingsUseCase:
    """Validate TenantSettingsVO, update tenant_settings, and log TENANT_SETTINGS_UPDATED."""

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        tenant_repo: TenantRepository,
        audit_repo: AuditLogRepository,
    ) -> None:
        self._uow_factory = uow_factory
        self._tenant_repo = tenant_repo
        self._audit_repo = audit_repo

    def execute(self, cmd: UpdateUniTenantSettingsCommand) -> dict[str, Any]:
        verify_uni_admin_access(cmd.actor_role)
        verify_tenant_access(
            actor_tenant_id=cmd.actor_tenant_id,
            resolved_tenant_id=cmd.resolved_tenant_id,
        )

        settings_vo = TenantSettingsVO(
            display_name=cmd.display_name,
            logo_url=cmd.logo_url,
            primary_color=cmd.primary_color,
            timezone=cmd.timezone,
        )

        with self._uow_factory():
            tenant = self._tenant_repo.get_by_id(cmd.resolved_tenant_id, for_update=True)
            if tenant is None:
                raise NotFoundDomainException("Tenant not found.", code="TENANT_NOT_FOUND")

            updated = self._tenant_repo.update_tenant_settings(
                tenant_id=cmd.resolved_tenant_id,
                settings=settings_vo,
            )
            self._audit_repo.record_provisioning_event(
                tenant_id=cmd.resolved_tenant_id,
                actor_id=cmd.actor_id,
                action="TENANT_SETTINGS_UPDATED",
                ip_address=cmd.ip_address,
                metadata={
                    "display_name": settings_vo.display_name,
                    "primary_color": settings_vo.primary_color,
                    "timezone": settings_vo.timezone,
                },
            )
            return updated
