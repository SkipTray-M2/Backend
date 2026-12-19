"""University Admin single-user provisioning and tenant-scoped directory use cases."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
import logging
from typing import Any, Callable
from uuid import UUID

from application.common.uow import UnitOfWork
from application.ports import AccountRepository, AuditLogRepository, SupabaseAuthGateway
from application.tenants.resolve_tenant import verify_tenant_access
from domain.accounts.policies import (
    CANTEEN_ADMIN_ROLE,
    GUEST_ROLE,
    STAFF_ROLE,
    STUDENT_ROLE,
    TEACHER_ROLE,
    UNI_ADMIN_ROLE,
    generate_temporary_password,
    validate_uni_user_provisioning_inputs,
    verify_uni_admin_access,
)
from domain.common.exceptions import ValidationDomainException

logger = logging.getLogger(__name__)

_FILTERABLE_DIRECTORY_ROLES: frozenset[str] = frozenset(
    {
        GUEST_ROLE,
        STUDENT_ROLE,
        TEACHER_ROLE,
        CANTEEN_ADMIN_ROLE,
        STAFF_ROLE,
        UNI_ADMIN_ROLE,
    }
)


@dataclass(frozen=True)
class ProvisionUniUserCommand:
    actor_id: UUID
    actor_role: str | None
    actor_tenant_id: UUID | None
    resolved_tenant_id: UUID | None
    email: str
    name: str
    role: str
    guest_expires_at: datetime | str | None = None
    id_number: str | None = None
    department: str | None = None
    phone_number: str | None = None
    ip_address: str | None = None


class ProvisionUniUserUseCase:
    """Provision a university user (including temporary GUEST accounts) within UNI_ADMIN's tenant."""

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        account_repo: AccountRepository,
        audit_repo: AuditLogRepository,
        auth_gateway: SupabaseAuthGateway,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._account_repo = account_repo
        self._audit_repo = audit_repo
        self._auth_gateway = auth_gateway
        self._clock = clock or (lambda: datetime.now(UTC))

    def execute(self, cmd: ProvisionUniUserCommand) -> dict[str, Any]:
        verify_uni_admin_access(cmd.actor_role)
        verify_tenant_access(
            actor_tenant_id=cmd.actor_tenant_id,
            resolved_tenant_id=cmd.resolved_tenant_id,
        )
        assert cmd.actor_tenant_id is not None
        target_tenant_id = cmd.actor_tenant_id

        temp_password = generate_temporary_password()
        (
            normalized_email,
            cleaned_name,
            normalized_role,
            expires_utc,
            cleaned_id_number,
            cleaned_department,
            cleaned_phone,
        ) = validate_uni_user_provisioning_inputs(
            email=cmd.email,
            name=cmd.name,
            role=cmd.role,
            password=temp_password,
            guest_expires_at=cmd.guest_expires_at,
            now_utc=self._clock(),
            roll_number=cmd.id_number,
            department=cmd.department,
            phone_number=cmd.phone_number,
        )

        auth_user_id = self._auth_gateway.create_user(
            email=normalized_email,
            password=temp_password,
            name=cleaned_name,
        )

        audit_action = "GUEST_PROVISIONED" if normalized_role == GUEST_ROLE else "STUDENT_PROVISIONED"
        audit_metadata: dict[str, Any] = {
            "email": normalized_email,
            "role": normalized_role,
        }
        if expires_utc is not None:
            audit_metadata["guest_expires_at"] = expires_utc.isoformat()

        try:
            with self._uow_factory():
                profile = self._account_repo.create_tenant_user_profile(
                    user_id=auth_user_id,
                    name=cleaned_name,
                    role=normalized_role,
                    tenant_id=target_tenant_id,
                    guest_expires_at=expires_utc,
                    id_number=cleaned_id_number,
                    department=cleaned_department,
                    phone_number=cleaned_phone,
                )
                self._audit_repo.record_provisioning_event(
                    tenant_id=target_tenant_id,
                    actor_id=cmd.actor_id,
                    target_user_id=auth_user_id,
                    action=audit_action,
                    target_role=normalized_role,
                    ip_address=cmd.ip_address,
                    metadata=audit_metadata,
                )
        except Exception:
            try:
                self._auth_gateway.delete_user(auth_user_id)
            except Exception as exc:
                logger.warning(
                    "Failed to roll back Supabase user %s after provisioning failure: %s",
                    auth_user_id,
                    type(exc).__name__,
                )
            raise

        return {
            **profile,
            "username": profile.get("id_number"),
            "email": normalized_email,
            "temporary_password": temp_password,
        }


@dataclass(frozen=True)
class ListUniUsersQuery:
    actor_role: str | None
    actor_tenant_id: UUID | None
    resolved_tenant_id: UUID | None
    role: str | None = None
    query: str | None = None
    page: int = 1
    page_size: int = 20


class ListUniUsersUseCase:
    """List university users strictly scoped to the authenticated UNI_ADMIN's university."""

    def __init__(self, account_repo: AccountRepository) -> None:
        self._account_repo = account_repo

    def execute(self, q: ListUniUsersQuery) -> dict[str, Any]:
        verify_uni_admin_access(q.actor_role)
        verify_tenant_access(
            actor_tenant_id=q.actor_tenant_id,
            resolved_tenant_id=q.resolved_tenant_id,
        )
        assert q.actor_tenant_id is not None

        normalized_role: str | None = None
        if q.role is not None and q.role.strip():
            candidate_role = q.role.strip().upper()
            if candidate_role not in _FILTERABLE_DIRECTORY_ROLES:
                raise ValidationDomainException(
                    f"Unsupported role filter '{q.role}'.",
                    code="INVALID_ROLE_FILTER",
                )
            normalized_role = candidate_role

        if q.page < 1 or q.page_size < 1 or q.page_size > 100:
            raise ValidationDomainException(
                "page must be >= 1 and page_size must be between 1 and 100.",
                code="INVALID_PAGINATION",
            )

        return self._account_repo.list_tenant_users(
            tenant_id=q.actor_tenant_id,
            role=normalized_role,
            query=q.query,
            page=q.page,
            page_size=q.page_size,
        )
