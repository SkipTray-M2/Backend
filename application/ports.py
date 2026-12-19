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
from domain.tenants.settings_vo import TenantSettingsVO


class TenantRepository(Protocol):
    def get_platform_metrics(self) -> dict[str, Any]: ...

    def get_platform_overview(self) -> dict[str, Any]: ...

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

    def slug_exists(self, slug: str, *, exclude_tenant_id: UUID | None = None) -> bool: ...

    def create_tenant_with_settings(
        self,
        *,
        tenant: TenantEntity,
        settings: TenantSettingsEntity,
    ) -> dict[str, Any]: ...

    def update_tenant(
        self,
        *,
        tenant_id: UUID,
        name: str | None = None,
        slug: str | None = None,
        is_active: bool | None = None,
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

    def name_exists(
        self,
        *,
        tenant_id: UUID,
        name: str,
        exclude_canteen_id: UUID | None = None,
    ) -> bool: ...

    def create_canteen_with_defaults(
        self,
        *,
        tenant_id: UUID,
        name: str,
        code: str | None = None,
    ) -> dict[str, Any]: ...

    def update_canteen(
        self,
        *,
        canteen_id: UUID,
        name: str | None = None,
        code: str | None = None,
        is_active: bool | None = None,
    ) -> dict[str, Any]: ...

    def count_active_orders(self, canteen_id: UUID) -> int: ...

    def list_canteen_user_ids(self, canteen_id: UUID) -> list[UUID]: ...

    def delete_canteen(self, canteen_id: UUID) -> None: ...


class AccountRepository(Protocol):
    def list_uni_admins(
        self,
        *,
        tenant_id: UUID | None,
        page: int,
        page_size: int,
    ) -> dict[str, Any]: ...

    def list_canteen_admins(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID | None,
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

    def list_student_id_numbers(self, *, tenant_id: UUID) -> set[str]: ...

    def create_student_profile(
        self,
        *,
        user_id: UUID,
        name: str,
        tenant_id: UUID,
        id_number: str | None = None,
        department: str | None = None,
        phone_number: str | None = None,
    ) -> dict[str, Any]: ...

    def create_tenant_user_profile(
        self,
        *,
        user_id: UUID,
        name: str,
        role: str,
        tenant_id: UUID,
        guest_expires_at: datetime | None = None,
        id_number: str | None = None,
        department: str | None = None,
        phone_number: str | None = None,
    ) -> dict[str, Any]: ...

    def list_tenant_users(
        self,
        *,
        tenant_id: UUID,
        role: str | None = None,
        query: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> dict[str, Any]: ...

    def complete_password_setup(self, *, user_id: UUID) -> None: ...

    def update_profile_phone_number(
        self,
        *,
        user_id: UUID,
        phone_number: str | None,
    ) -> dict[str, Any]: ...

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

    def list_strike_logs(
        self,
        *,
        tenant_id: UUID | None,
        student_id: UUID | None,
        page: int,
        page_size: int,
        query: str | None = None,
        action: str | None = None,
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
        tenant_id: UUID | None = None,
    ) -> dict[str, Any] | None: ...

    def delete_menu_item(
        self,
        *,
        canteen_id: UUID,
        item_id: UUID,
        tenant_id: UUID | None = None,
    ) -> bool: ...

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
        reference_id: UUID | None = None,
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

    def get_orders_by_ids(
        self,
        order_ids: list[UUID],
        *,
        for_update: bool = False,
    ) -> list[dict[str, Any]]: ...

    def batch_mark_orders_preparing(
        self,
        *,
        order_ids: list[UUID],
        preparation_started_at: datetime,
    ) -> list[dict[str, Any]]: ...

    def list_orders_for_delay_broadcast(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        slot_label: str,
        statuses: tuple[str, ...],
        for_update: bool = False,
    ) -> list[dict[str, Any]]: ...

    def shift_orders_target_ready_by_time(
        self,
        *,
        order_ids: list[UUID],
        delay_minutes: int,
    ) -> list[dict[str, Any]]: ...

    def create_order_delay_log(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        slot_label: str,
        delay_minutes: int,
        reason: str,
        affected_orders_count: int,
        broadcast_by: UUID,
    ) -> dict[str, Any]: ...

    def list_active_orders_for_user(self, *, tenant_id: UUID, user_id: UUID) -> list[dict[str, Any]]: ...

    def list_order_history_for_user(self, *, tenant_id: UUID, user_id: UUID) -> list[dict[str, Any]]: ...

    def list_kitchen_queue_orders(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        statuses: tuple[str, ...],
    ) -> list[dict[str, Any]]: ...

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
        payment_id: UUID | None = None,
    ) -> dict[str, Any]: ...

    def update_order_status(
        self,
        *,
        order_id: UUID,
        status: str,
        cancellation_reason: str | None = None,
        accepted_at: datetime | None = None,
        preparation_started_at: datetime | None = None,
        ready_at: datetime | None = None,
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

    def update_user_password(self, *, user_id: UUID, new_password: str) -> None: ...

    def delete_user(self, user_id: UUID) -> None: ...

    def revoke_sessions_for_users(self, user_ids: list[UUID]) -> None: ...


class SupabaseSessionAuthGateway(Protocol):
    def sign_in_with_password(self, *, email: str, password: str) -> dict[str, Any]: ...

    def refresh_session(self, *, refresh_token: str) -> dict[str, Any]: ...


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


class PaymentIntentRepository(Protocol):
    def lock_expired_unpaid_intents(
        self,
        *,
        now_utc: datetime,
        limit: int = 100,
    ) -> list[dict[str, Any]]: ...

    def mark_intent_expired(
        self,
        *,
        intent_id: UUID,
        cart_snapshot: dict[str, Any],
        updated_at: datetime,
    ) -> dict[str, Any]: ...


class AuthOrphanAuditRepository(Protocol):
    def record_orphan(
        self,
        *,
        auth_user_id: UUID,
        tenant_id: UUID,
        operation: str,
        failure_reason: str,
        attempted_at: datetime,
    ) -> dict[str, Any]: ...

    def list_orphans(
        self,
        *,
        tenant_id: UUID | None = None,
        status: str | None = None,
        page: int = 1,
        page_size: int = 25,
    ) -> dict[str, Any]: ...

    def get_for_update(self, orphan_id: UUID) -> dict[str, Any] | None: ...

    def claim_for_retry(self, orphan_id: UUID) -> dict[str, Any]: ...

    def mark_resolved(
        self,
        *,
        orphan_id: UUID,
        resolved_at: datetime,
    ) -> dict[str, Any]: ...

    def mark_retry_failed(
        self,
        *,
        orphan_id: UUID,
        failure_reason: str,
        attempted_at: datetime,
    ) -> dict[str, Any]: ...
