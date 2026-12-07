"""Safe canteen deletion use case with zero-active-orders 409 guard."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable
from uuid import UUID

from application.common.uow import UnitOfWork
from application.ports import AuditLogRepository, CanteenRepository
from application.tenants.resolve_tenant import verify_tenant_access
from domain.accounts.policies import verify_uni_admin_access
from domain.common.exceptions import (
    ActiveOrdersExistException,
    NotFoundDomainException,
    TenantAccessDeniedException,
)


@dataclass(frozen=True)
class DeleteCanteenCommand:
    actor_id: UUID
    actor_role: str | None
    actor_tenant_id: UUID | None
    resolved_tenant_id: UUID
    canteen_id: UUID
    ip_address: str | None = None


class DeleteCanteenUseCase:
    """Delete a canteen only when zero active orders remain."""

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        canteen_repo: CanteenRepository,
        audit_repo: AuditLogRepository,
    ) -> None:
        self._uow_factory = uow_factory
        self._canteen_repo = canteen_repo
        self._audit_repo = audit_repo

    def execute(self, cmd: DeleteCanteenCommand) -> None:
        verify_uni_admin_access(cmd.actor_role)
        verify_tenant_access(
            actor_tenant_id=cmd.actor_tenant_id,
            resolved_tenant_id=cmd.resolved_tenant_id,
        )

        with self._uow_factory():
            canteen = self._canteen_repo.get_by_id(cmd.canteen_id, for_update=True)
            if canteen is None:
                raise NotFoundDomainException("Canteen not found.", code="CANTEEN_NOT_FOUND")
            if str(canteen["tenant_id"]) != str(cmd.resolved_tenant_id):
                raise TenantAccessDeniedException("Canteen does not belong to the resolved tenant.")

            active_count = self._canteen_repo.count_active_orders(cmd.canteen_id)
            if active_count > 0:
                raise ActiveOrdersExistException(active_count, resource="canteen")

            self._canteen_repo.delete_canteen(cmd.canteen_id)
            self._audit_repo.record_provisioning_event(
                tenant_id=cmd.resolved_tenant_id,
                actor_id=cmd.actor_id,
                action="CANTEEN_DELETED",
                canteen_id=None,
                ip_address=cmd.ip_address,
                metadata={"name": canteen["name"], "canteen_id": str(cmd.canteen_id)},
            )
