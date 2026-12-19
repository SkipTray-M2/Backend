"""Use cases for listing and creating university canteens with default configs."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable
from uuid import UUID

from application.common.uow import UnitOfWork
from application.ports import AuditLogRepository, CanteenRepository
from application.tenants.resolve_tenant import verify_tenant_access
from domain.accounts.policies import (
    CANTEEN_ADMIN_ROLE,
    CONSUMER_ROLES,
    STAFF_ROLE,
    UNI_ADMIN_ROLE,
    verify_uni_admin_access,
)
from domain.common.exceptions import ForbiddenDomainException, ValidationDomainException

_TENANT_CANTEEN_READ_ROLES = frozenset({UNI_ADMIN_ROLE, CANTEEN_ADMIN_ROLE, STAFF_ROLE, *CONSUMER_ROLES})


class ListCanteensUseCase:
    def __init__(self, canteen_repo: CanteenRepository) -> None:
        self._canteen_repo = canteen_repo

    def execute(
        self,
        *,
        actor_role: str | None,
        actor_tenant_id: UUID | None,
        resolved_tenant_id: UUID,
        actor_canteen_id: UUID | None = None,
    ) -> list[dict[str, Any]]:
        if actor_role not in _TENANT_CANTEEN_READ_ROLES:
            raise ForbiddenDomainException("Canteen listing is restricted to authenticated tenant members.")
        verify_tenant_access(
            actor_tenant_id=actor_tenant_id,
            resolved_tenant_id=resolved_tenant_id,
        )
        canteens = self._canteen_repo.list_by_tenant(resolved_tenant_id)
        if actor_role in {CANTEEN_ADMIN_ROLE, STAFF_ROLE}:
            if actor_canteen_id is None:
                return []
            return [
                c
                for c in canteens
                if c.get("id") == actor_canteen_id and c.get("is_active", True)
            ]
        if actor_role != UNI_ADMIN_ROLE:
            return [c for c in canteens if c.get("is_active", True)]
        return canteens


@dataclass(frozen=True)
class CreateCanteenCommand:
    actor_id: UUID
    actor_role: str | None
    actor_tenant_id: UUID | None
    resolved_tenant_id: UUID
    name: str
    code: str | None = None
    ip_address: str | None = None


class CreateCanteenUseCase:
    """Create a canteen plus default lunch_slot_configs and canteen_tax_configs."""

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        canteen_repo: CanteenRepository,
        audit_repo: AuditLogRepository,
    ) -> None:
        self._uow_factory = uow_factory
        self._canteen_repo = canteen_repo
        self._audit_repo = audit_repo

    def execute(self, cmd: CreateCanteenCommand) -> dict[str, Any]:
        verify_uni_admin_access(cmd.actor_role)
        verify_tenant_access(
            actor_tenant_id=cmd.actor_tenant_id,
            resolved_tenant_id=cmd.resolved_tenant_id,
        )

        cleaned_name = (cmd.name or "").strip()
        if not cleaned_name or len(cleaned_name) > 150:
            raise ValidationDomainException(
                "Canteen name must be between 1 and 150 characters.",
                code="INVALID_CANTEEN_NAME",
            )

        with self._uow_factory():
            if self._canteen_repo.name_exists(
                tenant_id=cmd.resolved_tenant_id,
                name=cleaned_name,
            ):
                raise ValidationDomainException(
                    f"A canteen named '{cleaned_name}' already exists in this tenant.",
                    code="CANTEEN_EXISTS",
                )

            cleaned_code = (cmd.code or "").strip() or None
            canteen = self._canteen_repo.create_canteen_with_defaults(
                tenant_id=cmd.resolved_tenant_id,
                name=cleaned_name,
                code=cleaned_code,
            )
            self._audit_repo.record_provisioning_event(
                tenant_id=cmd.resolved_tenant_id,
                actor_id=cmd.actor_id,
                action="CANTEEN_CREATED",
                canteen_id=canteen["id"],
                ip_address=cmd.ip_address,
                metadata={"name": cleaned_name, "code": cleaned_code} if cleaned_code else {"name": cleaned_name},
            )
            return canteen
