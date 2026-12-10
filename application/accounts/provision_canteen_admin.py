"""Use case for provisioning a canteen-scoped CANTEEN_ADMIN account."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable
from uuid import UUID

from application.common.uow import UnitOfWork
from application.ports import (
    AccountRepository,
    AuditLogRepository,
    CanteenRepository,
    SupabaseAuthGateway,
)
from application.tenants.resolve_tenant import verify_tenant_access
from domain.accounts.policies import (
    CANTEEN_ADMIN_ROLE,
    generate_temporary_password,
    validate_uni_admin_inputs,
    verify_uni_admin_access,
)
from domain.common.exceptions import NotFoundDomainException, TenantAccessDeniedException


@dataclass(frozen=True)
class ProvisionCanteenAdminCommand:
    actor_id: UUID
    actor_role: str | None
    actor_tenant_id: UUID | None
    resolved_tenant_id: UUID
    name: str
    email: str
    canteen_id: UUID
    password: str | None = None
    ip_address: str | None = None


class ProvisionCanteenAdminUseCase:
    """Create Supabase Auth user + CANTEEN_ADMIN profile with must_change_password=True."""

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        canteen_repo: CanteenRepository,
        account_repo: AccountRepository,
        audit_repo: AuditLogRepository,
        auth_gateway: SupabaseAuthGateway,
    ) -> None:
        self._uow_factory = uow_factory
        self._canteen_repo = canteen_repo
        self._account_repo = account_repo
        self._audit_repo = audit_repo
        self._auth_gateway = auth_gateway

    def execute(self, cmd: ProvisionCanteenAdminCommand) -> dict[str, Any]:
        verify_uni_admin_access(cmd.actor_role)
        verify_tenant_access(
            actor_tenant_id=cmd.actor_tenant_id,
            resolved_tenant_id=cmd.resolved_tenant_id,
        )

        generated_password: str | None = None
        raw_password = (cmd.password or "").strip() if cmd.password else ""
        if not raw_password:
            generated_password = generate_temporary_password()
            raw_password = generated_password

        normalized_email, cleaned_name = validate_uni_admin_inputs(
            email=cmd.email,
            name=cmd.name,
            password=raw_password,
        )

        canteen = self._canteen_repo.get_by_id(cmd.canteen_id)
        if canteen is None:
            raise NotFoundDomainException("Canteen not found.", code="CANTEEN_NOT_FOUND")
        if str(canteen["tenant_id"]) != str(cmd.resolved_tenant_id):
            raise TenantAccessDeniedException("Canteen does not belong to the resolved tenant.")

        auth_user_id = self._auth_gateway.create_user(
            email=normalized_email,
            password=raw_password,
            name=cleaned_name,
        )

        try:
            with self._uow_factory():
                profile = self._account_repo.create_canteen_admin_profile(
                    user_id=auth_user_id,
                    name=cleaned_name,
                    tenant_id=cmd.resolved_tenant_id,
                    canteen_id=cmd.canteen_id,
                )
                self._audit_repo.record_provisioning_event(
                    tenant_id=cmd.resolved_tenant_id,
                    actor_id=cmd.actor_id,
                    target_user_id=auth_user_id,
                    canteen_id=cmd.canteen_id,
                    action="CANTEEN_ADMIN_PROVISIONED",
                    target_role=CANTEEN_ADMIN_ROLE,
                    ip_address=cmd.ip_address,
                    metadata={"email": normalized_email},
                )
                result: dict[str, Any] = {**profile, "email": normalized_email}
                if generated_password is not None:
                    result["temporary_password"] = generated_password
                return result
        except Exception:
            try:
                self._auth_gateway.delete_user(auth_user_id)
            except Exception:
                pass
            raise


class ListCanteenAdminsUseCase:
    """List tenant-scoped CANTEEN_ADMIN accounts for UNI_ADMIN governance."""

    def __init__(self, account_repo: AccountRepository) -> None:
        self._account_repo = account_repo

    def execute(
        self,
        *,
        actor_role: str | None,
        actor_tenant_id: UUID | None,
        resolved_tenant_id: UUID,
        canteen_id: UUID | None = None,
        page: int = 1,
        page_size: int = 25,
    ) -> dict[str, Any]:
        verify_uni_admin_access(actor_role)
        verify_tenant_access(
            actor_tenant_id=actor_tenant_id,
            resolved_tenant_id=resolved_tenant_id,
        )
        return self._account_repo.list_canteen_admins(
            tenant_id=resolved_tenant_id,
            canteen_id=canteen_id,
            page=max(1, page),
            page_size=max(1, min(page_size, 100)),
        )
