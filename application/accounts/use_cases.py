"""Use cases for listing and provisioning UNI_ADMIN accounts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable
from uuid import UUID

from application.common.uow import UnitOfWork
from application.ports import (
    AccountRepository,
    AuditLogRepository,
    SupabaseAuthGateway,
    TenantRepository,
)
from domain.accounts.policies import (
    DEVICE_PLATFORMS,
    STAFF_ROLE,
    UNI_ADMIN_ROLE,
    generate_temporary_password,
    validate_staff_inputs,
    validate_uni_admin_inputs,
    verify_super_admin_access,
)
from domain.common.exceptions import NotFoundDomainException, ValidationDomainException


@dataclass(frozen=True)
class ProvisionTenantAdminCommand:
    actor_id: UUID
    actor_role: str
    ip_address: str | None
    tenant_id: UUID
    name: str
    email: str
    password: str | None = None
    actor_must_change_password: bool = False


class ListUniAdminsUseCase:
    def __init__(
        self,
        account_repo: AccountRepository,
        tenant_repo: TenantRepository | None = None,
    ) -> None:
        self._account_repo = account_repo
        self._tenant_repo = tenant_repo

    def execute(
        self,
        *,
        actor_role: str,
        tenant_id: UUID | None = None,
        page: int = 1,
        page_size: int = 25,
        actor_must_change_password: bool = False,
        verify_tenant_exists: bool = False,
    ) -> dict[str, Any]:
        verify_super_admin_access(
            actor_role,
            must_change_password=actor_must_change_password,
        )
        if verify_tenant_exists and tenant_id is not None and self._tenant_repo is not None:
            if self._tenant_repo.get_by_id(tenant_id) is None:
                raise NotFoundDomainException(
                    "Target university tenant not found.",
                    code="TENANT_NOT_FOUND",
                )
        return self._account_repo.list_uni_admins(
            tenant_id=tenant_id,
            page=max(1, page),
            page_size=max(1, min(page_size, 100)),
        )


class ProvisionTenantAdminUseCase:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        tenant_repo: TenantRepository,
        account_repo: AccountRepository,
        audit_repo: AuditLogRepository,
        auth_gateway: SupabaseAuthGateway,
    ) -> None:
        self._uow_factory = uow_factory
        self._tenant_repo = tenant_repo
        self._account_repo = account_repo
        self._audit_repo = audit_repo
        self._auth_gateway = auth_gateway

    def execute(self, cmd: ProvisionTenantAdminCommand) -> dict[str, Any]:
        verify_super_admin_access(
            cmd.actor_role,
            must_change_password=cmd.actor_must_change_password,
        )
        was_generated = cmd.password is None
        resolved_password = generate_temporary_password() if was_generated else cmd.password
        normalized_email, cleaned_name = validate_uni_admin_inputs(
            email=cmd.email,
            name=cmd.name,
            password=resolved_password or "",
        )

        tenant = self._tenant_repo.get_by_id(cmd.tenant_id)
        if tenant is None:
            raise NotFoundDomainException("Target university tenant not found.", code="TENANT_NOT_FOUND")
        if not tenant["is_active"]:
            raise ValidationDomainException(
                "Cannot provision a UNI_ADMIN for a suspended tenant.",
                code="TENANT_INACTIVE",
            )

        auth_user_id = self._auth_gateway.create_user(
            email=normalized_email,
            password=resolved_password or "",
            name=cleaned_name,
        )

        try:
            with self._uow_factory():
                profile = self._account_repo.create_uni_admin_profile(
                    user_id=auth_user_id,
                    name=cleaned_name,
                    tenant_id=cmd.tenant_id,
                )
                self._audit_repo.record_provisioning_event(
                    tenant_id=cmd.tenant_id,
                    actor_id=cmd.actor_id,
                    target_user_id=auth_user_id,
                    action="UNI_ADMIN_PROVISIONED",
                    target_role=UNI_ADMIN_ROLE,
                    ip_address=cmd.ip_address,
                    metadata={"email": normalized_email},
                )
        except Exception:
            try:
                self._auth_gateway.delete_user(auth_user_id)
            except Exception:
                pass
            raise

        profile["email"] = normalized_email
        if was_generated:
            profile["temporary_password"] = resolved_password
        return profile


@dataclass(frozen=True)
class ProvisionCanteenStaffCommand:
    actor_id: UUID
    tenant_id: UUID
    canteen_id: UUID
    ip_address: str | None
    name: str
    email: str
    password: str | None = None
    id_number: str | None = None


class ListCanteenStaffUseCase:
    def __init__(self, account_repo: AccountRepository) -> None:
        self._account_repo = account_repo

    def execute(self, *, tenant_id: UUID, canteen_id: UUID) -> list[dict[str, Any]]:
        return self._account_repo.list_canteen_staff(tenant_id=tenant_id, canteen_id=canteen_id)


class ProvisionCanteenStaffUseCase:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        account_repo: AccountRepository,
        audit_repo: AuditLogRepository,
        auth_gateway: SupabaseAuthGateway,
    ) -> None:
        self._uow_factory = uow_factory
        self._account_repo = account_repo
        self._audit_repo = audit_repo
        self._auth_gateway = auth_gateway

    def execute(self, cmd: ProvisionCanteenStaffCommand) -> dict[str, Any]:
        generated_password: str | None = None
        raw_password = (cmd.password or "").strip() if cmd.password else ""
        if not raw_password:
            generated_password = generate_temporary_password()
            raw_password = generated_password

        normalized_email, cleaned_name, cleaned_id_number = validate_staff_inputs(
            email=cmd.email,
            name=cmd.name,
            password=raw_password,
            id_number=cmd.id_number,
        )

        auth_user_id = self._auth_gateway.create_user(
            email=normalized_email,
            password=raw_password,
            name=cleaned_name,
        )

        try:
            with self._uow_factory():
                profile = self._account_repo.create_staff_profile(
                    user_id=auth_user_id,
                    name=cleaned_name,
                    id_number=cleaned_id_number,
                    tenant_id=cmd.tenant_id,
                    canteen_id=cmd.canteen_id,
                )
                self._audit_repo.record_provisioning_event(
                    tenant_id=cmd.tenant_id,
                    actor_id=cmd.actor_id,
                    target_user_id=auth_user_id,
                    canteen_id=cmd.canteen_id,
                    action="STAFF_PROVISIONED",
                    target_role=STAFF_ROLE,
                    ip_address=cmd.ip_address,
                    metadata={"email": normalized_email},
                )
        except Exception:
            try:
                self._auth_gateway.delete_user(auth_user_id)
            except Exception:
                pass
            raise

        profile["email"] = normalized_email
        if generated_password is not None:
            profile["temporary_password"] = generated_password
        return profile


class RegisterDeviceTokenUseCase:
    def __init__(self, account_repo: AccountRepository) -> None:
        self._account_repo = account_repo

    def execute(
        self,
        *,
        tenant_id: UUID,
        user_id: UUID,
        push_token: str,
        platform: str,
    ) -> dict[str, Any]:
        cleaned_token = (push_token or "").strip()
        if not cleaned_token or len(cleaned_token) > 512:
            raise ValidationDomainException("push_token must be between 1 and 512 characters.", code="INVALID_TOKEN")
        normalized_platform = (platform or "").strip().upper()
        if normalized_platform not in DEVICE_PLATFORMS:
            raise ValidationDomainException("platform must be IOS or ANDROID.", code="INVALID_PLATFORM")
        return self._account_repo.upsert_device_token(
            tenant_id=tenant_id,
            user_id=user_id,
            push_token=cleaned_token,
            platform=normalized_platform,
        )
