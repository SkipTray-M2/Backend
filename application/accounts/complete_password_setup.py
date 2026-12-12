"""First-login password rotation use case for PRD 4B."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Callable
from uuid import UUID

from application.common.uow import UnitOfWork
from application.ports import AccountRepository, AuditLogRepository, SupabaseAuthGateway
from application.tenants.resolve_tenant import verify_tenant_access
from domain.accounts.policies import (
    SUPER_ADMIN_ROLE,
    ensure_guest_not_expired,
    validate_password_strength,
)


@dataclass(frozen=True)
class CompletePasswordSetupCommand:
    actor_id: UUID
    actor_tenant_id: UUID | None
    resolved_tenant_id: UUID | None
    new_password: str
    actor_role: str | None = None
    ip_address: str | None = None


class CompleteFirstLoginPasswordSetupUseCase:
    """Update credentials via Supabase Auth Admin API, clear flag, and log PASSWORD_ROTATED."""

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

    def execute(self, cmd: CompletePasswordSetupCommand) -> dict[str, Any]:
        if cmd.actor_role != SUPER_ADMIN_ROLE:
            if cmd.resolved_tenant_id is None:
                verify_tenant_access(
                    actor_tenant_id=cmd.actor_tenant_id,
                    resolved_tenant_id=cmd.actor_tenant_id,
                )
            else:
                verify_tenant_access(
                    actor_tenant_id=cmd.actor_tenant_id,
                    resolved_tenant_id=cmd.resolved_tenant_id,
                )

        profile = self._account_repo.get_profile(cmd.actor_id)
        if profile is not None:
            ensure_guest_not_expired(
                role=profile.get("role"),
                guest_expires_at=profile.get("guest_expires_at"),
                now_utc=self._clock(),
            )

        cleaned_password = validate_password_strength(cmd.new_password)

        self._auth_gateway.update_user_password(
            user_id=cmd.actor_id,
            new_password=cleaned_password,
        )

        with self._uow_factory():
            self._account_repo.complete_password_setup(user_id=cmd.actor_id)
            if cmd.resolved_tenant_id is not None:
                self._audit_repo.record_provisioning_event(
                    tenant_id=cmd.resolved_tenant_id,
                    actor_id=cmd.actor_id,
                    target_user_id=cmd.actor_id,
                    action="PASSWORD_ROTATED",
                    ip_address=cmd.ip_address,
                )

        return {"must_change_password": False}
