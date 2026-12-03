"""Use cases for Canteen Admin staff listing and provisioning."""

from __future__ import annotations

import uuid

from domain.accounts.policies import validate_uni_admin_inputs
from domain.common.exceptions import ForbiddenDomainException
from infrastructure.persistence.models import PublicAdminProvisioningAuditLog, PublicProfile
from infrastructure.persistence.uow import DjangoUnitOfWork
from infrastructure.supabase.client import SupabaseAdminClient


def list_canteen_staff(*, actor) -> list[PublicProfile]:
    if getattr(actor, "canteen_id", None) is None:
        raise ForbiddenDomainException("Canteen assignment is required.")
    return list(
        PublicProfile.objects.filter(
            tenant_id=actor.tenant_id,
            canteen_id=actor.canteen_id,
            role="STAFF",
        ).order_by("name")
    )


def provision_staff(
    *,
    actor,
    email: str,
    name: str,
    password: str,
    ip_address: str | None = None,
    auth_gateway=None,
) -> PublicProfile:
    """Create a STAFF Supabase Auth user, profile row, and STAFF_PROVISIONED audit log."""
    if getattr(actor, "canteen_id", None) is None:
        raise ForbiddenDomainException("Canteen assignment is required.")

    normalized_email, cleaned_name = validate_uni_admin_inputs(
        email=email,
        name=name,
        password=password,
    )
    gateway = auth_gateway or SupabaseAdminClient()
    user_id = gateway.create_user(
        email=normalized_email,
        password=password,
        name=cleaned_name,
    )

    with DjangoUnitOfWork():
        profile = PublicProfile.objects.create(
            id=user_id,
            name=cleaned_name,
            role="STAFF",
            tenant_id=actor.tenant_id,
            canteen_id=actor.canteen_id,
            must_change_password=True,
        )
        PublicAdminProvisioningAuditLog.objects.create(
            id=uuid.uuid4(),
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
