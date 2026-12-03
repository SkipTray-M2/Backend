"""Dependency wiring for PRD 5B use cases."""

from __future__ import annotations

from django.conf import settings

from application.accounts.device_use_cases import RegisterDeviceUseCase
from application.accounts.favorites_use_cases import (
    AddFavoriteUseCase,
    DeleteFavoriteUseCase,
    ListFavoritesUseCase,
)
from application.accounts.provision_staff import (
    ListCanteenStaff,
    ProvisionCanteenStaff,
)
from application.accounts.use_cases import (
    ListUniAdminsUseCase,
    ProvisionTenantAdminUseCase,
)
from application.audit.use_cases import (
    ListProvisioningAuditLogsUseCase,
    ListSecurityAuditLogsUseCase,
)
from application.canteens.admin_config import (
    GetCanteenSchedule,
    GetCanteenTaxConfig,
    UpdateCanteenSchedule,
    UpdateCanteenTaxConfig,
)
from application.canteens.admin_inventory import (
    CreateInventoryProduct,
    ListInventoryLedger,
    ListInventoryProducts,
    RecordDailyFood,
    RecordStockMovement,
)
from application.canteens.admin_menu import (
    DeleteMenuItem,
    ListCanteenMenuItems,
    UpsertMenuItem,
)
from application.canteens.scheduling_queries import (
    GetCanteenQueueStatus,
    GetCanteenSlots,
)
from application.canteens.tag_special import TagItemAsSpecial
from application.canteens.toggle_sold_out import ToggleItemSoldOut
from application.orders.consumer_orders import CancelOrder, GetActiveOrders
from application.orders.kitchen_queue import (
    BroadcastSlotDelay,
    GetKitchenQueue,
    TransitionKitchenOrder,
)
from application.orders.mark_no_show import MarkOrderNoShow
from application.orders.override_collection import ManualCollectionOverride
from application.orders.place_order import PlaceOrder
from application.orders.reorder import OneTapReorder, OneTapReorderPreview
from application.orders.request_otp import RequestCollectionOTP
from application.orders.reset_otp import ResetOTPAttempts
from application.orders.verify_pickup import VerifyPickup
from application.reviews.admin_reviews import ListCanteenReviews, ReplyToItemReview
from application.reviews.submit_review import SubmitOrderReviews
from application.tenants.use_cases import (
    CreateTenantUseCase,
    DeleteTenantCascadeUseCase,
    GetPlatformMetricsUseCase,
    ListTenantsUseCase,
    ToggleTenantStatusUseCase,
    UpdateTenantSettingsUseCase,
)
from infrastructure.persistence.canteen_admin_repositories import (
    DjangoAdminReviewRepository,
    DjangoCanteenAdminMenuRepository,
    DjangoCanteenConfigRepository,
    DjangoCanteenInventoryRepository,
    DjangoCanteenStaffRepository,
    DjangoNoShowRepository,
    LoggingRealtimeMenuBroadcaster,
)
from infrastructure.persistence.consumer_account_repositories import (
    DjangoDeviceRepository,
    DjangoFavoriteRepository,
)
from infrastructure.persistence.consumer_engagement_repositories import (
    DjangoItemReviewRepository,
    DjangoReorderRepository,
    DjangoRequestCollectionOTPRepository,
)
from infrastructure.persistence.consumer_order_repositories import (
    DjangoConsumerOrderRepository,
    LoggingPushNotificationGateway,
)
from infrastructure.persistence.handover_repositories import (
    DjangoMenuItemQuickMenuRepository,
    DjangoOrderHandoverRepository,
)
from infrastructure.persistence.kitchen_repositories import (
    DjangoKitchenOrderRepository,
)
from infrastructure.persistence.repositories import (
    DjangoAccountRepository,
    DjangoAuditLogRepository,
    DjangoTenantRepository,
)
from infrastructure.persistence.scheduling_repositories import (
    DjangoCanteenSchedulingRepository,
)
from infrastructure.persistence.uow import DjangoUnitOfWork
from infrastructure.supabase.client import SupabaseAdminClient


def build_use_cases(auth_gateway=None):
    tenant_repo = DjangoTenantRepository()
    account_repo = DjangoAccountRepository()
    audit_repo = DjangoAuditLogRepository()
    gateway = auth_gateway or SupabaseAdminClient()

    return {
        "get_platform_metrics": GetPlatformMetricsUseCase(tenant_repo),
        "list_tenants": ListTenantsUseCase(tenant_repo),
        "create_tenant": CreateTenantUseCase(DjangoUnitOfWork, tenant_repo, audit_repo),
        "update_tenant_settings": UpdateTenantSettingsUseCase(
            DjangoUnitOfWork, tenant_repo, audit_repo
        ),
        "toggle_tenant_status": ToggleTenantStatusUseCase(
            DjangoUnitOfWork, tenant_repo, audit_repo, gateway
        ),
        "delete_tenant_cascade": DeleteTenantCascadeUseCase(
            DjangoUnitOfWork, tenant_repo, gateway
        ),
        "list_uni_admins": ListUniAdminsUseCase(account_repo),
        "provision_uni_admin": ProvisionTenantAdminUseCase(
            DjangoUnitOfWork,
            tenant_repo,
            account_repo,
            audit_repo,
            gateway,
        ),
        "list_provisioning_audit": ListProvisioningAuditLogsUseCase(audit_repo),
        "list_security_audit": ListSecurityAuditLogsUseCase(audit_repo),
    }


def build_dev4_use_cases(otp_secret_key: str | bytes | None = None):
    menu_repo = DjangoMenuItemQuickMenuRepository()
    handover_repo = DjangoOrderHandoverRepository()
    secret_key = (
        otp_secret_key
        if otp_secret_key is not None
        else (getattr(settings, "OTP_HMAC_SECRET", "") or settings.SECRET_KEY)
    )

    return {
        "tag_special": TagItemAsSpecial(DjangoUnitOfWork, menu_repo),
        "toggle_sold_out": ToggleItemSoldOut(DjangoUnitOfWork, menu_repo),
        "verify_pickup": VerifyPickup(DjangoUnitOfWork, handover_repo, secret_key),
        "reset_otp": ResetOTPAttempts(DjangoUnitOfWork, handover_repo),
        "override_collection": ManualCollectionOverride(
            DjangoUnitOfWork, handover_repo
        ),
    }


def build_prd1b_scheduling_use_cases():
    scheduling_repo = DjangoCanteenSchedulingRepository()
    return {
        "get_slots": GetCanteenSlots(scheduling_repo),
        "get_queue_status": GetCanteenQueueStatus(scheduling_repo),
    }


def build_prd1b_account_use_cases():
    favorite_repo = DjangoFavoriteRepository()
    device_repo = DjangoDeviceRepository()
    return {
        "list_favorites": ListFavoritesUseCase(favorite_repo),
        "add_favorite": AddFavoriteUseCase(DjangoUnitOfWork, favorite_repo),
        "delete_favorite": DeleteFavoriteUseCase(DjangoUnitOfWork, favorite_repo),
        "register_device": RegisterDeviceUseCase(DjangoUnitOfWork, device_repo),
    }


def build_prd1b_order_use_cases():
    order_repo = DjangoConsumerOrderRepository()
    push_gateway = LoggingPushNotificationGateway()
    return {
        "place_order": PlaceOrder(
            DjangoUnitOfWork, order_repo, push_gateway=push_gateway
        ),
        "get_active_orders": GetActiveOrders(order_repo),
        "cancel_order": CancelOrder(DjangoUnitOfWork, order_repo),
    }


def build_prd1b_engagement_use_cases(otp_secret_key: str | bytes | None = None):
    reorder_repo = DjangoReorderRepository()
    order_repo = DjangoConsumerOrderRepository()
    push_gateway = LoggingPushNotificationGateway()
    place_order = PlaceOrder(DjangoUnitOfWork, order_repo, push_gateway=push_gateway)
    otp_repo = DjangoRequestCollectionOTPRepository()
    review_repo = DjangoItemReviewRepository()
    secret_key = (
        otp_secret_key
        if otp_secret_key is not None
        else (getattr(settings, "OTP_HMAC_SECRET", "") or settings.SECRET_KEY)
    )
    return {
        "reorder_preview": OneTapReorderPreview(reorder_repo),
        "reorder_execute": OneTapReorder(reorder_repo, place_order),
        "request_otp": RequestCollectionOTP(DjangoUnitOfWork, otp_repo, secret_key),
        "submit_reviews": SubmitOrderReviews(DjangoUnitOfWork, review_repo),
    }


def build_prd2b_kitchen_use_cases():
    kitchen_repo = DjangoKitchenOrderRepository()
    push_gateway = LoggingPushNotificationGateway()
    return {
        "get_queue": GetKitchenQueue(kitchen_repo),
        "transition_order": TransitionKitchenOrder(
            DjangoUnitOfWork, kitchen_repo, push_gateway=push_gateway
        ),
        "broadcast_delay": BroadcastSlotDelay(
            DjangoUnitOfWork, kitchen_repo, push_gateway=push_gateway
        ),
    }


def build_prd3b_canteen_use_cases():
    menu_repo = DjangoCanteenAdminMenuRepository()
    inv_repo = DjangoCanteenInventoryRepository()
    cfg_repo = DjangoCanteenConfigRepository()
    broadcaster = LoggingRealtimeMenuBroadcaster()
    return {
        "list_menu": ListCanteenMenuItems(menu_repo),
        "upsert_menu": UpsertMenuItem(
            DjangoUnitOfWork, menu_repo, broadcaster=broadcaster
        ),
        "delete_menu": DeleteMenuItem(
            DjangoUnitOfWork, menu_repo, broadcaster=broadcaster
        ),
        "list_products": ListInventoryProducts(inv_repo),
        "create_product": CreateInventoryProduct(DjangoUnitOfWork, inv_repo),
        "list_ledger": ListInventoryLedger(inv_repo),
        "record_movement": RecordStockMovement(DjangoUnitOfWork, inv_repo),
        "record_daily_food": RecordDailyFood(DjangoUnitOfWork, inv_repo),
        "get_schedule": GetCanteenSchedule(cfg_repo),
        "update_schedule": UpdateCanteenSchedule(DjangoUnitOfWork, cfg_repo),
        "get_tax_config": GetCanteenTaxConfig(cfg_repo),
        "update_tax_config": UpdateCanteenTaxConfig(DjangoUnitOfWork, cfg_repo),
    }


def build_prd3b_admin_ops_use_cases(auth_gateway=None):
    staff_repo = DjangoCanteenStaffRepository()
    audit_repo = DjangoAuditLogRepository()
    gateway = auth_gateway or SupabaseAdminClient()
    review_repo = DjangoAdminReviewRepository()
    no_show_repo = DjangoNoShowRepository()
    push_gateway = LoggingPushNotificationGateway()
    return {
        "list_staff": ListCanteenStaff(staff_repo),
        "provision_staff": ProvisionCanteenStaff(
            DjangoUnitOfWork, staff_repo, audit_repo, gateway
        ),
        "list_reviews": ListCanteenReviews(review_repo),
        "reply_review": ReplyToItemReview(DjangoUnitOfWork, review_repo),
        "mark_no_show": MarkOrderNoShow(
            DjangoUnitOfWork, no_show_repo, push_gateway=push_gateway
        ),
    }
