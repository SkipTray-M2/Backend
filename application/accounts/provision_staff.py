"""Use cases for Canteen Admin staff listing and provisioning."""

from __future__ import annotations

from typing import Any

from application.common.uow import UnitOfWork
from application.ports import AuditLogRepository, CanteenStaffRepository, SupabaseAuthGateway
from domain.accounts.policies import validate_uni_admin_inputs
from domain.common.exceptions import ForbiddenDomainException


def list_canteen_staff(*, actor, staff_repo: CanteenStaffRepository) -> list[Any]:
    if getattr(actor, "canteen_id", None) is None:
        raise ForbiddenDomainException("Canteen assignment is required.")
    return staff_repo.list_staff(tenant_id=actor.tenant_id, canteen_id=actor.canteen_id)


def provision_staff(
    *,
    actor,
    email: str,
    name: str,
    password: str,
    staff_repo: CanteenStaffRepository,
    audit_repo: AuditLogRepository,
    auth_gateway: SupabaseAuthGateway,
    uow: UnitOfWork,
    ip_address: str | None = None,
) -> Any:
    """Create a STAFF Supabase Auth user, profile row, and STAFF_PROVISIONED audit log."""
    if getattr(actor, "canteen_id", None) is None:
        raise ForbiddenDomainException("Canteen assignment is required.")

    normalized_email, cleaned_name = validate_uni_admin_inputs(
        email=email,
        name=name,
        password=password,
    )
    user_id = auth_gateway.create_user(
        email=normalized_email,
        password=password,
        name=cleaned_name,
    )

    with uow:
        profile = staff_repo.create_staff_profile(
            user_id=user_id,
            name=cleaned_name,
            tenant_id=actor.tenant_id,
            canteen_id=actor.canteen_id,
        )
        audit_repo.record_provisioning_event(
            tenant_id=actor.tenant_id,
            actor_id=actor.id,
            target_user_id=profile.id,
            canteen_id=actor.canteen_id,
            action="STAFF_PROVISIONED",
            target_role="STAFF",
            ip_address=ip_address,
            metadata={"email": normalized_email},
        )
    return profile
