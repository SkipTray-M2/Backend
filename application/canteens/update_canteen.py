"""Use case for updating university canteen metadata and active status (PRD 4B)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable
from uuid import UUID

from application.common.uow import UnitOfWork
from application.ports import AuditLogRepository, CanteenRepository
from application.tenants.resolve_tenant import verify_tenant_access
from domain.accounts.policies import verify_uni_admin_access
from domain.common.exceptions import (
    NotFoundDomainException,
    TenantAccessDeniedException,
    ValidationDomainException,
)


@dataclass(frozen=True)
class UpdateCanteenCommand:
    actor_id: UUID
    actor_role: str | None
    actor_tenant_id: UUID | None
    resolved_tenant_id: UUID
    canteen_id: UUID
    name: str | None = None
    code: str | None = None
    is_active: bool | None = None
    ip_address: str | None = None


class UpdateCanteenUseCase:
    """Update a tenant-scoped canteen's name, code, or active status."""

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        canteen_repo: CanteenRepository,
        audit_repo: AuditLogRepository,
    ) -> None:
        self._uow_factory = uow_factory
        self._canteen_repo = canteen_repo
        self._audit_repo = audit_repo

    def execute(self, cmd: UpdateCanteenCommand) -> dict[str, Any]:
        verify_uni_admin_access(cmd.actor_role)
        verify_tenant_access(
            actor_tenant_id=cmd.actor_tenant_id,
            resolved_tenant_id=cmd.resolved_tenant_id,
        )

        if cmd.name is None and cmd.code is None and cmd.is_active is None:
            raise ValidationDomainException(
                "Provide at least one canteen field to update.",
                code="EMPTY_UPDATE",
            )

        cleaned_name: str | None = None
        if cmd.name is not None:
            cleaned_name = cmd.name.strip()
            if not cleaned_name or len(cleaned_name) > 150:
                raise ValidationDomainException(
                    "Canteen name must be between 1 and 150 characters.",
                    code="INVALID_CANTEEN_NAME",
                )

        cleaned_code: str | None = None
        if cmd.code is not None:
            cleaned_code = cmd.code.strip()

        with self._uow_factory():
            canteen = self._canteen_repo.get_by_id(cmd.canteen_id, for_update=True)
            if canteen is None:
                raise NotFoundDomainException("Canteen not found.", code="CANTEEN_NOT_FOUND")
            if str(canteen["tenant_id"]) != str(cmd.resolved_tenant_id):
                raise TenantAccessDeniedException("Canteen does not belong to the resolved tenant.")

            if cleaned_name is not None and cleaned_name.lower() != str(canteen["name"]).lower():
                if self._canteen_repo.name_exists(
                    tenant_id=cmd.resolved_tenant_id,
                    name=cleaned_name,
                    exclude_canteen_id=cmd.canteen_id,
                ):
                    raise ValidationDomainException(
                        f"A canteen named '{cleaned_name}' already exists in this tenant.",
                        code="CANTEEN_EXISTS",
                    )

            updated = self._canteen_repo.update_canteen(
                canteen_id=cmd.canteen_id,
                name=cleaned_name,
                code=cleaned_code,
                is_active=cmd.is_active,
            )
            self._audit_repo.record_provisioning_event(
                tenant_id=cmd.resolved_tenant_id,
                actor_id=cmd.actor_id,
                action="CANTEEN_UPDATED",
                canteen_id=cmd.canteen_id,
                ip_address=cmd.ip_address,
                metadata={
                    k: v
                    for k, v in {
                        "name": cleaned_name,
                        "code": cleaned_code,
                        "is_active": cmd.is_active,
                    }.items()
                    if v is not None
                },
            )
            return updated
