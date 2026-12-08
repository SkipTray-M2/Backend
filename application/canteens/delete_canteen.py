"""Safe canteen deletion use case with zero-active-orders 409 guard."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable
from uuid import UUID

from application.common.uow import UnitOfWork
from application.ports import AuditLogRepository, CanteenRepository, SupabaseAuthGateway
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
    """Delete a canteen and its assigned staff/admin accounts when zero active orders remain."""

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        canteen_repo: CanteenRepository,
        audit_repo: AuditLogRepository,
        auth_gateway: SupabaseAuthGateway | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._canteen_repo = canteen_repo
        self._audit_repo = audit_repo
        self._auth_gateway = auth_gateway

    def execute(self, cmd: DeleteCanteenCommand) -> None:
        verify_uni_admin_access(cmd.actor_role)
        verify_tenant_access(
            actor_tenant_id=cmd.actor_tenant_id,
            resolved_tenant_id=cmd.resolved_tenant_id,
        )

        deleted_user_ids: list[UUID] = []
        with self._uow_factory():
            canteen = self._canteen_repo.get_by_id(cmd.canteen_id, for_update=True)
            if canteen is None:
                raise NotFoundDomainException("Canteen not found.", code="CANTEEN_NOT_FOUND")
            if str(canteen["tenant_id"]) != str(cmd.resolved_tenant_id):
                raise TenantAccessDeniedException("Canteen does not belong to the resolved tenant.")

            active_count = self._canteen_repo.count_active_orders(cmd.canteen_id)
            if active_count > 0:
                raise ActiveOrdersExistException(active_count, resource="canteen")

            deleted_user_ids = self._canteen_repo.list_canteen_user_ids(cmd.canteen_id)
            self._canteen_repo.delete_canteen(cmd.canteen_id)
            self._audit_repo.record_provisioning_event(
                tenant_id=cmd.resolved_tenant_id,
                actor_id=cmd.actor_id,
                action="CANTEEN_DELETED",
                canteen_id=None,
                ip_address=cmd.ip_address,
                metadata={
                    "name": canteen["name"],
                    "canteen_id": str(cmd.canteen_id),
                    "cascade_deleted_users_count": len(deleted_user_ids),
                },
            )

        # Best-effort Supabase Auth cleanup after DB transaction commits.
        if self._auth_gateway is not None:
            for user_id in deleted_user_ids:
                try:
                    self._auth_gateway.delete_user(user_id)
                except Exception:
                    # Non-fatal after DB teardown; logged in gateway.
                    continue
