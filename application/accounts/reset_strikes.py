"""Student strike listing and locked strike reset use cases (PRD 4B)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable
from uuid import UUID

from application.common.uow import UnitOfWork
from application.ports import AccountRepository, AuditLogRepository
from application.tenants.resolve_tenant import verify_tenant_access
from domain.accounts.policies import verify_uni_admin_access
from domain.common.exceptions import (
    NotFoundDomainException,
    TenantAccessDeniedException,
    ValidationDomainException,
)


class ListStudentStrikesUseCase:
    def __init__(self, account_repo: AccountRepository) -> None:
        self._account_repo = account_repo

    def execute(
        self,
        *,
        actor_role: str | None,
        actor_tenant_id: UUID | None,
        resolved_tenant_id: UUID,
        query: str | None = None,
        suspended_only: bool = False,
        page: int = 1,
        page_size: int = 20,
    ) -> dict[str, Any]:
        verify_uni_admin_access(actor_role)
        verify_tenant_access(
            actor_tenant_id=actor_tenant_id,
            resolved_tenant_id=resolved_tenant_id,
        )
        if page < 1 or page_size < 1 or page_size > 100:
            raise ValidationDomainException("Pagination must satisfy page >= 1 and 1 <= page_size <= 100.")
        return self._account_repo.list_student_strikes(
            tenant_id=resolved_tenant_id,
            query=query,
            suspended_only=suspended_only,
            page=page,
            page_size=page_size,
        )


@dataclass(frozen=True)
class ResetStudentStrikesCommand:
    actor_id: UUID
    actor_role: str | None
    actor_tenant_id: UUID | None
    resolved_tenant_id: UUID
    target_user_id: UUID
    reason: str
    ip_address: str | None = None


class ResetStudentStrikesUseCase:
    """Lock profile row, reset strike_count=0 & suspended_until=None, and write dual audit logs."""

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        account_repo: AccountRepository,
        audit_repo: AuditLogRepository,
    ) -> None:
        self._uow_factory = uow_factory
        self._account_repo = account_repo
        self._audit_repo = audit_repo

    def execute(self, cmd: ResetStudentStrikesCommand) -> dict[str, Any]:
        verify_uni_admin_access(cmd.actor_role)
        verify_tenant_access(
            actor_tenant_id=cmd.actor_tenant_id,
            resolved_tenant_id=cmd.resolved_tenant_id,
        )

        cleaned_reason = (cmd.reason or "").strip()
        if not cleaned_reason:
            raise ValidationDomainException(
                "A reason is required to reset student strikes.",
                code="INVALID_REASON",
            )

        with self._uow_factory():
            profile = self._account_repo.get_profile_for_update(cmd.target_user_id)
            if profile is None:
                raise NotFoundDomainException("Target user profile not found.", code="PROFILE_NOT_FOUND")
            if str(profile["tenant_id"]) != str(cmd.resolved_tenant_id):
                raise TenantAccessDeniedException("Target user does not belong to the resolved tenant.")

            previous_strikes = int(profile["strike_count"] or 0)
            self._account_repo.reset_student_strikes(user_id=cmd.target_user_id)

            self._audit_repo.record_strike_audit(
                tenant_id=cmd.resolved_tenant_id,
                student_id=cmd.target_user_id,
                actor_id=cmd.actor_id,
                action="STRIKES_RESET",
                previous_strikes=previous_strikes,
                new_strikes=0,
                reason=cleaned_reason,
            )
            self._audit_repo.record_provisioning_event(
                tenant_id=cmd.resolved_tenant_id,
                actor_id=cmd.actor_id,
                target_user_id=cmd.target_user_id,
                action="STRIKES_RESET",
                target_role=profile["role"],
                ip_address=cmd.ip_address,
                metadata={"previous_strikes": previous_strikes, "reason": cleaned_reason},
            )
            return {
                "id": profile["id"],
                "name": profile["name"],
                "strike_count": 0,
                "suspended_until": None,
            }
