"""Use cases for UNI_ADMIN campus user listing and provisioning (STUDENT, TEACHER, GUEST, STAFF, CANTEEN_ADMIN)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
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
    CAMPUS_USER_PROVISIONING_ROLES,
    CANTEEN_ADMIN_ROLE,
    GUEST_ROLE,
    STAFF_ROLE,
    STUDENT_ROLE,
    TEACHER_ROLE,
    generate_temporary_password,
    validate_campus_user_inputs,
    verify_uni_admin_access,
)
from domain.common.exceptions import (
    NotFoundDomainException,
    TenantAccessDeniedException,
    ValidationDomainException,
)

_ROLE_AUDIT_ACTION = {
    STUDENT_ROLE: "STUDENT_PROVISIONED",
    TEACHER_ROLE: "TEACHER_PROVISIONED",
    GUEST_ROLE: "GUEST_PROVISIONED",
    STAFF_ROLE: "STAFF_PROVISIONED",
    CANTEEN_ADMIN_ROLE: "CANTEEN_ADMIN_PROVISIONED",
}


@dataclass(frozen=True)
class ProvisionCampusUserCommand:
    actor_id: UUID
    actor_role: str | None
    actor_tenant_id: UUID | None
    resolved_tenant_id: UUID
    name: str
    email: str
    role: str
    canteen_id: UUID | None = None
    guest_expires_at: datetime | None = None
    password: str | None = None
    ip_address: str | None = None


class ProvisionCampusUserUseCase:
    """Create Supabase Auth user + tenant-scoped campus profile with server-generated temp password."""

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

    def execute(self, cmd: ProvisionCampusUserCommand) -> dict[str, Any]:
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

        normalized_email, cleaned_name, normalized_role, normalized_expiry = validate_campus_user_inputs(
            email=cmd.email,
            name=cmd.name,
            password=raw_password,
            role=cmd.role,
            canteen_id=cmd.canteen_id,
            guest_expires_at=cmd.guest_expires_at,
        )

        if cmd.canteen_id is not None:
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
                profile = self._account_repo.create_campus_user_profile(
                    user_id=auth_user_id,
                    name=cleaned_name,
                    role=normalized_role,
                    tenant_id=cmd.resolved_tenant_id,
                    canteen_id=cmd.canteen_id,
                    guest_expires_at=normalized_expiry,
                )
                metadata: dict[str, Any] = {"email": normalized_email}
                if normalized_expiry is not None:
                    metadata["guest_expires_at"] = normalized_expiry.isoformat()
                self._audit_repo.record_provisioning_event(
                    tenant_id=cmd.resolved_tenant_id,
                    actor_id=cmd.actor_id,
                    target_user_id=auth_user_id,
                    canteen_id=cmd.canteen_id,
                    action=_ROLE_AUDIT_ACTION[normalized_role],
                    target_role=normalized_role,
                    ip_address=cmd.ip_address,
                    metadata=metadata,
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


class ListCampusUsersUseCase:
    """List tenant-scoped campus users for UNI_ADMIN governance."""

    def __init__(self, account_repo: AccountRepository) -> None:
        self._account_repo = account_repo

    def execute(
        self,
        *,
        actor_role: str | None,
        actor_tenant_id: UUID | None,
        resolved_tenant_id: UUID,
        query: str | None = None,
        role: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> dict[str, Any]:
        verify_uni_admin_access(actor_role)
        verify_tenant_access(
            actor_tenant_id=actor_tenant_id,
            resolved_tenant_id=resolved_tenant_id,
        )
        normalized_role: str | None = None
        if role is not None and role.strip():
            normalized_role = role.strip().upper()
            if normalized_role not in CAMPUS_USER_PROVISIONING_ROLES:
                raise ValidationDomainException(
                    "Invalid role filter.",
                    code="INVALID_ROLE",
                )
        return self._account_repo.list_campus_users(
            tenant_id=resolved_tenant_id,
            query=query,
            role=normalized_role,
            page=page,
            page_size=page_size,
        )
