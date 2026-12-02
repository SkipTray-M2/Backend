"""Repository and external gateway protocols for PRD 5B."""

from __future__ import annotations

from typing import Any, Protocol
from uuid import UUID

from domain.tenants.entities import TenantEntity, TenantSettingsEntity
from domain.tenants.settings_vo import TenantSettingsVO


class TenantRepository(Protocol):
    def get_platform_metrics(self) -> dict[str, Any]: ...

    def list_tenants(
        self,
        *,
        query: str | None,
        is_active: bool | None,
        page: int,
        page_size: int,
    ) -> dict[str, Any]: ...

    def get_by_id(self, tenant_id: UUID, *, for_update: bool = False) -> dict[str, Any] | None: ...

    def get_by_slug(self, slug: str) -> dict[str, Any] | None: ...

    def slug_exists(self, slug: str) -> bool: ...

    def create_tenant_with_settings(
        self,
        *,
        tenant: TenantEntity,
        settings: TenantSettingsEntity,
    ) -> dict[str, Any]: ...

    def update_tenant_settings(
        self,
        *,
        tenant_id: UUID,
        settings: TenantSettingsEntity | TenantSettingsVO,
    ) -> dict[str, Any]: ...

    def set_tenant_active(self, *, tenant_id: UUID, is_active: bool) -> dict[str, Any]: ...

    def count_active_orders(self, tenant_id: UUID) -> int: ...

    def list_non_super_admin_user_ids(self, tenant_id: UUID) -> list[UUID]: ...

    def delete_tenant_cascade(self, tenant_id: UUID) -> None: ...


class CanteenRepository(Protocol):
    def list_by_tenant(self, tenant_id: UUID) -> list[dict[str, Any]]: ...

    def get_by_id(self, canteen_id: UUID, *, for_update: bool = False) -> dict[str, Any] | None: ...

    def name_exists(self, *, tenant_id: UUID, name: str) -> bool: ...

    def create_canteen_with_defaults(
        self,
        *,
        tenant_id: UUID,
        name: str,
    ) -> dict[str, Any]: ...

    def count_active_orders(self, canteen_id: UUID) -> int: ...

    def delete_canteen(self, canteen_id: UUID) -> None: ...


class AccountRepository(Protocol):
    def list_uni_admins(
        self,
        *,
        tenant_id: UUID | None,
        page: int,
        page_size: int,
    ) -> dict[str, Any]: ...

    def create_uni_admin_profile(
        self,
        *,
        user_id: UUID,
        name: str,
        tenant_id: UUID,
    ) -> dict[str, Any]: ...

    def create_canteen_admin_profile(
        self,
        *,
        user_id: UUID,
        name: str,
        tenant_id: UUID,
        canteen_id: UUID,
    ) -> dict[str, Any]: ...

    def complete_password_setup(self, *, user_id: UUID) -> None: ...

    def list_student_strikes(
        self,
        *,
        tenant_id: UUID,
        query: str | None,
        suspended_only: bool,
        page: int,
        page_size: int,
    ) -> dict[str, Any]: ...

    def get_profile_for_update(self, user_id: UUID) -> dict[str, Any] | None: ...

    def reset_student_strikes(self, *, user_id: UUID) -> None: ...


class AuditLogRepository(Protocol):
    def record_provisioning_event(
        self,
        *,
        tenant_id: UUID,
        actor_id: UUID,
        action: str,
        target_user_id: UUID | None = None,
        canteen_id: UUID | None = None,
        target_role: str | None = None,
        ip_address: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None: ...

    def record_strike_audit(
        self,
        *,
        tenant_id: UUID,
        student_id: UUID,
        actor_id: UUID,
        action: str,
        previous_strikes: int,
        new_strikes: int,
        reason: str,
    ) -> None: ...

    def list_provisioning_logs(
        self,
        *,
        tenant_id: UUID | None,
        action: str | None,
        page: int,
        page_size: int,
    ) -> dict[str, Any]: ...

    def list_strike_logs(
        self,
        *,
        tenant_id: UUID,
        student_id: UUID | None,
        page: int,
        page_size: int,
    ) -> dict[str, Any]: ...

    def list_security_logs(
        self,
        *,
        tenant_id: UUID | None,
        canteen_id: UUID | None,
        action_type: str | None,
        page: int,
        page_size: int,
    ) -> dict[str, Any]: ...


class SupabaseAuthGateway(Protocol):
    def create_user(self, *, email: str, password: str, name: str) -> UUID: ...

    def update_user_password(self, *, user_id: UUID, new_password: str) -> None: ...

    def delete_user(self, user_id: UUID) -> None: ...

    def revoke_sessions_for_users(self, user_ids: list[UUID]) -> None: ...
