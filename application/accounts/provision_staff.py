"""Application use cases for PRD 3B Canteen Staff Listing & Provisioning."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from application.canteens.admin_menu import AdminActor
from application.common.uow import UnitOfWork
from application.ports import AuditLogRepository, SupabaseAuthGateway
from domain.accounts.policies import validate_uni_admin_inputs
from domain.common.exceptions import ForbiddenDomainException, ValidationDomainException


@dataclass(frozen=True)
class StaffMemberRecord:
    id: UUID
    name: str
    id_number: str | None
    role: str
    canteen_id: UUID
    must_change_password: bool


class CanteenStaffRepository(Protocol):
    def list_staff(
        self, *, tenant_id: UUID, canteen_id: UUID
    ) -> list[StaffMemberRecord]: ...

    def create_staff_profile(
        self,
        *,
        user_id: UUID,
        name: str,
        id_number: str | None,
        tenant_id: UUID,
        canteen_id: UUID,
    ) -> StaffMemberRecord: ...


def _assert_staff_manager(actor: AdminActor) -> UUID:
    if actor.role != "CANTEEN_ADMIN" or actor.canteen_id is None:
        raise ForbiddenDomainException(
            "Only an assigned CANTEEN_ADMIN can manage canteen staff."
        )
    return actor.canteen_id


class ListCanteenStaff:
    def __init__(self, repo: CanteenStaffRepository) -> None:
        self._repo = repo

    def execute(self, *, actor: AdminActor) -> list[StaffMemberRecord]:
        canteen_id = _assert_staff_manager(actor)
        return self._repo.list_staff(tenant_id=actor.tenant_id, canteen_id=canteen_id)


@dataclass(frozen=True)
class ProvisionCanteenStaffCommand:
    actor: AdminActor
    name: str
    email: str
    password: str
    id_number: str | None = None


class ProvisionCanteenStaff:
    """Create Supabase Auth user, STAFF profile (must_change_password=True), and audit log."""

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        staff_repo: CanteenStaffRepository,
        audit_repo: AuditLogRepository,
        auth_gateway: SupabaseAuthGateway,
    ) -> None:
        self._uow_factory = uow_factory
        self._staff_repo = staff_repo
        self._audit_repo = audit_repo
        self._auth_gateway = auth_gateway

    def execute(self, cmd: ProvisionCanteenStaffCommand) -> StaffMemberRecord:
        canteen_id = _assert_staff_manager(cmd.actor)
        normalized_email, cleaned_name = validate_uni_admin_inputs(
            email=cmd.email, name=cmd.name, password=cmd.password
        )
        cleaned_id_number = (cmd.id_number or "").strip() or None
        if cleaned_id_number is not None and len(cleaned_id_number) > 64:
            raise ValidationDomainException(
                "id_number must be at most 64 characters.",
                code="INVALID_ID_NUMBER",
            )

        auth_user_id = self._auth_gateway.create_user(
            email=normalized_email,
            password=cmd.password,
            name=cleaned_name,
        )
        try:
            with self._uow_factory():
                profile = self._staff_repo.create_staff_profile(
                    user_id=auth_user_id,
                    name=cleaned_name,
                    id_number=cleaned_id_number,
                    tenant_id=cmd.actor.tenant_id,
                    canteen_id=canteen_id,
                )
                self._audit_repo.record_provisioning_event(
                    tenant_id=cmd.actor.tenant_id,
                    actor_id=cmd.actor.user_id,
                    action="STAFF_PROVISIONED",
                    target_user_id=auth_user_id,
                    canteen_id=canteen_id,
                    target_role="STAFF",
                    ip_address=cmd.actor.ip_address,
                    metadata={
                        "email": normalized_email,
                        "id_number": cleaned_id_number,
                    },
                )
                return profile
        except Exception:
            try:
                self._auth_gateway.delete_user(auth_user_id)
            except Exception:  # noqa: BLE001, S110
                pass
            raise
