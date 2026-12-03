"""Repository and external gateway protocols for PRD 1B, PRD 3B, and PRD 5B."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Protocol
from uuid import UUID

from domain.canteens.entities import (
    CanteenTaxConfigEntity,
    InventoryProductEntity,
    MenuItemEntity,
)
from domain.canteens.scheduling import LunchSlotConfigEntity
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

    def get_profile(self, user_id: UUID, *, for_update: bool = False) -> dict[str, Any] | None: ...

    def update_profile_strikes(
        self,
        *,
        user_id: UUID,
        strike_count: int,
        suspended_until: datetime | None,
    ) -> dict[str, Any]: ...

    def record_strike_audit(
        self,
        *,
        tenant_id: UUID,
        actor_id: UUID,
        student_id: UUID,
        order_id: UUID,
        action: str,
        strikes_before: int,
        strikes_after: int,
        suspended_until_after: datetime | None,
    ) -> None: ...

    def list_canteen_staff(self, *, tenant_id: UUID, canteen_id: UUID) -> list[dict[str, Any]]: ...

    def create_staff_profile(
        self,
        *,
        user_id: UUID,
        name: str,
        id_number: str | None,
        tenant_id: UUID,
        canteen_id: UUID,
    ) -> dict[str, Any]: ...

    def upsert_device_token(
        self,
        *,
        tenant_id: UUID,
        user_id: UUID,
        push_token: str,
        platform: str,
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

    def record_security_event(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        order_id: UUID,
        actor_id: UUID,
        action_type: str,
        attempt_count: int = 0,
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


class CanteenRepository(Protocol):
    def get_canteen(self, canteen_id: UUID, *, tenant_id: UUID | None = None) -> dict[str, Any] | None: ...

    def get_lunch_slot_config(self, canteen_id: UUID, *, for_update: bool = False) -> dict[str, Any] | None: ...

    def upsert_lunch_slot_config(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        config: LunchSlotConfigEntity,
    ) -> dict[str, Any]: ...

    def get_tax_config(self, canteen_id: UUID) -> dict[str, Any] | None: ...

    def upsert_tax_config(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        config: CanteenTaxConfigEntity,
    ) -> dict[str, Any]: ...

    def get_slot_order_counts(self, canteen_id: UUID, target_date: date) -> dict[str, int]: ...

    def count_concurrent_active_orders(self, canteen_id: UUID) -> int: ...

    def list_active_orders_for_canteen(self, canteen_id: UUID) -> list[dict[str, Any]]: ...


class MenuRepository(Protocol):
    def list_menu_items(self, canteen_id: UUID) -> list[dict[str, Any]]: ...

    def get_menu_items_by_ids(self, item_ids: list[UUID], *, for_update: bool = False) -> list[dict[str, Any]]: ...

    def upsert_menu_item(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        item_id: UUID | None,
        entity: MenuItemEntity,
    ) -> dict[str, Any]: ...

    def partial_update_menu_item(
        self,
        *,
        canteen_id: UUID,
        item_id: UUID,
        updates: dict[str, Any],
    ) -> dict[str, Any] | None: ...

    def delete_menu_item(self, *, canteen_id: UUID, item_id: UUID) -> bool: ...

    def sync_sold_out_for_product(self, *, product_id: UUID, is_sold_out: bool) -> None: ...


class InventoryRepository(Protocol):
    def list_products(self, canteen_id: UUID) -> list[dict[str, Any]]: ...

    def create_product(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        entity: InventoryProductEntity,
    ) -> dict[str, Any]: ...

    def get_products_by_ids(self, product_ids: list[UUID], *, for_update: bool = False) -> list[dict[str, Any]]: ...

    def update_product_stock(self, *, product_id: UUID, new_stock: int) -> dict[str, Any]: ...

    def append_transaction(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        product_id: UUID,
        transaction_type: str,
        quantity: int,
        notes: str,
        created_by: UUID,
    ) -> dict[str, Any]: ...

    def list_ledger(
        self,
        *,
        canteen_id: UUID,
        product_id: UUID | None,
        page: int,
        page_size: int,
    ) -> dict[str, Any]: ...

    def upsert_daily_food(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        product_id: UUID,
        record_date: date,
        opening_quantity: int,
        sold_quantity: int,
        wasted_quantity: int,
    ) -> dict[str, Any]: ...


class OrderRepository(Protocol):
    def get_by_idempotency_key(
        self,
        *,
        tenant_id: UUID,
        user_id: UUID,
        idempotency_key: str,
    ) -> dict[str, Any] | None: ...

    def get_order_by_id(self, order_id: UUID, *, for_update: bool = False) -> dict[str, Any] | None: ...

    def list_active_orders_for_user(self, *, tenant_id: UUID, user_id: UUID) -> list[dict[str, Any]]: ...

    def next_daily_order_number(self, *, canteen_id: UUID, order_date: date) -> int: ...

    def create_order_with_items(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        user_id: UUID,
        order_number: int,
        pickup_time: str,
        requested_pickup_time: str,
        target_ready_by_time: datetime,
        prep_time_minutes: int,
        is_takeaway: bool,
        idempotency_key: str,
        subtotal_amount: Decimal,
        total_tax_amount: Decimal,
        total_amount: Decimal,
        items: list[dict[str, Any]],
    ) -> dict[str, Any]: ...

    def update_order_status(
        self,
        *,
        order_id: UUID,
        status: str,
        cancellation_reason: str | None = None,
    ) -> dict[str, Any]: ...

    def get_otp_challenge(self, order_id: UUID, *, for_update: bool = False) -> dict[str, Any] | None: ...

    def upsert_otp_challenge(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        user_id: UUID,
        order_id: UUID,
        otp_hash: str,
        expires_at: datetime,
        resend_available_at: datetime,
        max_attempts: int,
    ) -> dict[str, Any]: ...


class FavoriteRepository(Protocol):
    def list_favorites(self, *, tenant_id: UUID, user_id: UUID) -> list[dict[str, Any]]: ...

    def get_favorite_by_id(self, *, favorite_id: UUID, user_id: UUID) -> dict[str, Any] | None: ...

    def create_favorite(
        self,
        *,
        tenant_id: UUID,
        user_id: UUID,
        favorite_type: str,
        canteen_id: UUID,
        menu_item_id: UUID | None,
        preset_name: str | None,
        preset_items: list[dict[str, Any]] | None,
    ) -> dict[str, Any]: ...

    def delete_favorite(self, *, favorite_id: UUID, user_id: UUID) -> bool: ...


class ReviewRepository(Protocol):
    def list_reviews_for_canteen(self, *, canteen_id: UUID, unanswered_only: bool) -> list[dict[str, Any]]: ...

    def get_review_by_id(self, review_id: UUID) -> dict[str, Any] | None: ...

    def existing_review_item_ids(self, *, order_id: UUID) -> set[UUID]: ...

    def create_reviews(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        order_id: UUID,
        user_id: UUID,
        reviews: list[dict[str, Any]],
    ) -> list[dict[str, Any]]: ...

    def save_admin_reply(
        self,
        *,
        review_id: UUID,
        admin_reply: str,
    ) -> dict[str, Any]: ...


class NotificationRepository(Protocol):
    def create_notification(
        self,
        *,
        user_id: UUID,
        order_id: UUID | None,
        order_number: int | None,
        status: str,
        title: str,
        message: str,
    ) -> dict[str, Any]: ...

    def list_user_device_tokens(self, *, user_id: UUID) -> list[str]: ...


class PushNotificationGateway(Protocol):
    def send_push(
        self,
        *,
        tokens: list[str],
        title: str,
        body: str,
        data: dict[str, Any] | None = None,
    ) -> None: ...


class SupabaseAuthGateway(Protocol):
    def create_user(self, *, email: str, password: str, name: str) -> UUID: ...

    def delete_user(self, user_id: UUID) -> None: ...

    def revoke_sessions_for_users(self, user_ids: list[UUID]) -> None: ...
