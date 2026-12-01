"""Repository and external gateway protocols for PRD 5B."""

from __future__ import annotations

from typing import Any, Protocol
from uuid import UUID

from domain.tenants.entities import TenantEntity, TenantSettingsEntity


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
        settings: TenantSettingsEntity,
    ) -> dict[str, Any]: ...

    def set_tenant_active(self, *, tenant_id: UUID, is_active: bool) -> dict[str, Any]: ...

    def count_active_orders(self, tenant_id: UUID) -> int: ...

    def list_non_super_admin_user_ids(self, tenant_id: UUID) -> list[UUID]: ...

    def delete_tenant_cascade(self, tenant_id: UUID) -> None: ...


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

    def list_provisioning_logs(
        self,
        *,
        tenant_id: UUID | None,
        action: str | None,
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

    def delete_user(self, user_id: UUID) -> None: ...

    def revoke_sessions_for_users(self, user_ids: list[UUID]) -> None: ...
