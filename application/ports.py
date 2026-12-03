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


class CanteenStaffRepository(Protocol):
    def list_staff(self, *, tenant_id: UUID, canteen_id: UUID) -> list[Any]: ...

    def create_staff_profile(
        self,
        *,
        user_id: UUID,
        name: str,
        tenant_id: UUID,
        canteen_id: UUID,
    ) -> Any: ...


class CanteenMenuRepository(Protocol):
    def list_items(self, *, tenant_id: UUID, canteen_id: UUID) -> list[Any]: ...

    def get_item(self, *, item_id: UUID, tenant_id: UUID, canteen_id: UUID) -> Any | None: ...

    def item_exists(self, *, item_id: UUID, tenant_id: UUID, canteen_id: UUID) -> bool: ...

    def create_item(self, *, tenant_id: UUID, canteen_id: UUID, data: dict[str, Any]) -> Any: ...

    def update_item(self, item: Any, data: dict[str, Any]) -> Any: ...

    def delete_item(self, *, item_id: UUID, tenant_id: UUID, canteen_id: UUID) -> int: ...

    def sync_sold_out_by_product(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        inv_product_id: UUID,
        is_sold_out: bool,
    ) -> int: ...


class CanteenInventoryRepository(Protocol):
    def list_products(self, *, tenant_id: UUID, canteen_id: UUID) -> list[Any]: ...

    def get_product(
        self,
        *,
        product_id: UUID,
        tenant_id: UUID,
        canteen_id: UUID,
        for_update: bool = False,
    ) -> Any | None: ...

    def create_product(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        name: str,
        unit: str,
        current_stock: Any,
        reorder_level: Any,
    ) -> Any: ...

    def update_product_stock(self, product: Any, *, current_stock: Any) -> Any: ...

    def list_transactions(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        product_id: UUID | None = None,
    ) -> list[Any]: ...

    def create_transaction(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        product_id: UUID,
        actor_id: UUID,
        movement_type: str,
        quantity_delta: Any,
        resulting_stock: Any,
        reason: str,
    ) -> Any: ...

    def upsert_daily_food(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        item_id: UUID,
        record_date: Any,
        prepared_qty: int,
        leftover_qty: int,
        notes: str,
        updated_by: UUID,
    ) -> Any: ...


class CanteenConfigRepository(Protocol):
    def get_schedule(self, *, tenant_id: UUID, canteen_id: UUID) -> Any | None: ...

    def upsert_schedule(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        slot_mode: str,
        timezone: str,
        slots: list[dict[str, Any]],
    ) -> Any: ...

    def get_tax_config(self, *, tenant_id: UUID, canteen_id: UUID) -> Any | None: ...

    def upsert_tax_config(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        gst_rate_percent: Any,
        gstin: str,
        is_tax_inclusive: bool,
    ) -> Any: ...


class CanteenOrderNoShowRepository(Protocol):
    def get_order_for_update(self, *, order_id: UUID, tenant_id: UUID, canteen_id: UUID) -> Any | None: ...

    def mark_order_no_show(self, order: Any) -> Any: ...

    def get_consumer_for_update(self, *, user_id: UUID, tenant_id: UUID) -> Any | None: ...

    def increment_consumer_strike(self, consumer: Any, *, suspended_until: Any | None) -> Any: ...

    def record_strike_and_notification(
        self,
        *,
        tenant_id: UUID,
        user_id: UUID,
        order_id: UUID,
        actor_id: UUID,
        strikes_before: int,
        strikes_after: int,
        suspended_until_after: Any | None,
        title: str,
        body: str,
    ) -> None: ...


class CanteenReviewRepository(Protocol):
    def list_reviews(self, *, tenant_id: UUID, canteen_id: UUID) -> list[Any]: ...

    def get_review_for_update(self, *, review_id: UUID, tenant_id: UUID, canteen_id: UUID) -> Any | None: ...

    def save_reply(self, review: Any, *, admin_reply: str, replied_by: UUID, replied_at: Any) -> Any: ...
