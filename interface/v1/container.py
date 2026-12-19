"""Dependency wiring for PRD 5B, PRD 4B, PRD 3B, and PRD 1B use cases."""

from __future__ import annotations

from django.conf import settings

from application.accounts.auth_sessions import (
    MobileLoginUseCase,
    RefreshTokenUseCase,
)
from application.accounts.complete_password_setup import (
    CompleteFirstLoginPasswordSetupUseCase,
)
from application.accounts.provision_canteen_admin import (
    ListCanteenAdminsUseCase,
    ProvisionCanteenAdminUseCase,
)
from application.accounts.provision_students_csv import (
    BulkImportStudentsUseCase,
    GetStudentProvisioningTemplateUseCase,
)
from application.accounts.reset_strikes import (
    ListStudentStrikesUseCase,
    ResetStudentStrikesUseCase,
)
from application.accounts.uni_users import (
    ListUniUsersUseCase,
    ProvisionUniUserUseCase,
)
from application.accounts.update_phone_number import UpdateAccountPhoneNumberUseCase
from application.accounts.use_cases import (
    ListCanteenStaffUseCase,
    ListUniAdminsUseCase,
    ProvisionCanteenStaffUseCase,
    ProvisionTenantAdminUseCase,
    RegisterDeviceTokenUseCase,
)
from application.audit.query_tenant_audit import QueryTenantAuditUseCase
from application.audit.use_cases import (
    ListProvisioningAuditLogsUseCase,
    ListSecurityAuditLogsUseCase,
    ListStrikeAuditLogsUseCase,
)
from application.canteens.create_canteen import (
    CreateCanteenUseCase,
    ListCanteensUseCase,
)
from application.canteens.delete_canteen import DeleteCanteenUseCase
from application.canteens.update_canteen import UpdateCanteenUseCase
from application.tenants.resolve_tenant import ResolveTenantUseCase
from application.tenants.update_settings import UpdateTenantSettingsUseCase as UniUpdateTenantSettingsUseCase
from application.canteens.admin_use_cases import (
    DeleteMenuItemUseCase,
    GetCanteenScheduleUseCase,
    GetCanteenTaxConfigUseCase,
    ListMenuItemsUseCase,
    UpdateCanteenScheduleUseCase,
    UpdateCanteenTaxConfigUseCase,
    UpsertMenuItemUseCase,
)
from application.canteens.consumer_use_cases import (
    GetCanteenQueueStatusUseCase,
    GetCanteenSlotsUseCase,
)
from application.canteens.tag_special import TagItemAsSpecial
from application.canteens.toggle_sold_out import ToggleItemSoldOut
from application.favorites.manage_favorites import (
    CreateFavoriteUseCase,
    ListFavoritesUseCase,
    RemoveFavoriteUseCase,
)
from application.inventory.use_cases import (
    CreateInventoryProductUseCase,
    ListInventoryLedgerUseCase,
    ListInventoryProductsUseCase,
    RecordDailyFoodUseCase,
    RecordStockMovementUseCase,
)
from application.notifications.dispatch_push import DispatchOrderNotification
from application.orders.admin_use_cases import MarkOrderNoShowUseCase
from application.orders.batch_prepare import BatchPrepareOrders
from application.orders.broadcast_delay import BroadcastPrepDelayAlert
from application.orders.consumer_use_cases import (
    CancelOrderUseCase,
    ListActiveOrdersUseCase,
    ListOrderHistoryUseCase,
    PlaceOrderUseCase,
)
from application.orders.get_kitchen_queue import GetKitchenQueueUseCase
from application.orders.override_collection import ManualCollectionOverride
from application.orders.reorder import (
    OneTapReorderPreviewUseCase,
    OneTapReorderUseCase,
)
from application.orders.request_otp import RequestCollectionOTPUseCase
from application.orders.reset_otp import ResetOTPAttempts
from application.orders.transition_status import TransitionOrderStatusUseCase
from application.orders.verify_pickup import VerifyPickup
from application.payments.release_expired_stock_holds import ReleaseExpiredStockHoldsUseCase
from application.payments.use_cases import RefundOrderPaymentUseCase
from application.reviews.submit_review import SubmitItemReviewsUseCase
from application.reviews.use_cases import (
    ListCanteenReviewsUseCase,
    ReplyToItemReviewUseCase,
)
from application.tenants.use_cases import (
    CreateTenantUseCase,
    DeleteTenantCascadeUseCase,
    ListAuthOrphanAuditsUseCase,
    RetryAuthOrphanCleanupUseCase,
    GetPlatformMetricsUseCase,
    GetPlatformOverviewUseCase,
    GetTenantDetailUseCase,
    ListTenantsUseCase,
    ToggleTenantStatusUseCase,
    UpdateTenantSettingsUseCase,
    UpdateTenantUseCase,
)
from infrastructure.notifications.expo_push_adapter import ExpoPushAdapter
from infrastructure.payments.gateways import ZohoPaymentsAdapter
from infrastructure.payments.repositories import (
    DjangoPaymentIntentRepository as DjangoZohoPaymentIntentRepository,
)
from infrastructure.persistence.handover_repositories import (
    DjangoMenuItemQuickMenuRepository,
    DjangoOrderHandoverRepository,
)
from infrastructure.persistence.repositories import (
    DjangoAccountRepository,
    DjangoAuditLogRepository,
    DjangoCanteenRepository,
    DjangoFavoriteRepository,
    DjangoInventoryRepository,
    DjangoMenuRepository,
    DjangoNotificationRepository,
    DjangoOrderRepository,
    DjangoPaymentIntentRepository,
    DjangoReviewRepository,
    DjangoAuthOrphanAuditRepository,
    DjangoTenantRepository,
)
from infrastructure.persistence.uow import DjangoUnitOfWork
from infrastructure.supabase.client import SupabaseAdminClient


def build_use_cases(auth_gateway=None, push_gateway=None, payment_gateway=None):
    tenant_repo = DjangoTenantRepository()
    auth_orphan_repo = DjangoAuthOrphanAuditRepository()
    canteen_repo = DjangoCanteenRepository()
    account_repo = DjangoAccountRepository()
    audit_repo = DjangoAuditLogRepository()
    canteen_repo = DjangoCanteenRepository()
    menu_repo = DjangoMenuRepository()
    inventory_repo = DjangoInventoryRepository()
    order_repo = DjangoOrderRepository()
    favorite_repo = DjangoFavoriteRepository()
    review_repo = DjangoReviewRepository()
    notification_repo = DjangoNotificationRepository()
    payment_intent_repo = DjangoPaymentIntentRepository()

    gateway = auth_gateway or SupabaseAdminClient()
    pusher = push_gateway or ExpoPushAdapter()
    otp_secret = getattr(settings, "OTP_HMAC_SECRET", "") or settings.SECRET_KEY

    refund_use_case = RefundOrderPaymentUseCase(
        DjangoUnitOfWork,
        DjangoZohoPaymentIntentRepository(),
        payment_gateway or {"ZOHO_PAY": ZohoPaymentsAdapter()},
    )

    dispatch_notification = DispatchOrderNotification(
        notification_repo,
        pusher,
        uow_factory=DjangoUnitOfWork,
    )

    place_order_uc = PlaceOrderUseCase(
        DjangoUnitOfWork,
        account_repo,
        canteen_repo,
        menu_repo,
        inventory_repo,
        order_repo,
        notification_repo,
        pusher,
    )

    return {
        # PRD 5B
        "get_platform_metrics": GetPlatformMetricsUseCase(tenant_repo),
        "get_platform_overview": GetPlatformOverviewUseCase(tenant_repo),
        "list_tenants": ListTenantsUseCase(tenant_repo),
        "get_tenant_detail": GetTenantDetailUseCase(tenant_repo),
        "create_tenant": CreateTenantUseCase(DjangoUnitOfWork, tenant_repo, audit_repo),
        "update_tenant": UpdateTenantUseCase(DjangoUnitOfWork, tenant_repo, audit_repo, gateway),
        "update_tenant_settings": UpdateTenantSettingsUseCase(DjangoUnitOfWork, tenant_repo, audit_repo),
        "toggle_tenant_status": ToggleTenantStatusUseCase(DjangoUnitOfWork, tenant_repo, audit_repo, gateway),
        "delete_tenant_cascade": DeleteTenantCascadeUseCase(
            DjangoUnitOfWork,
            tenant_repo,
            gateway,
            auth_orphan_repo,
        ),
        "list_auth_orphans": ListAuthOrphanAuditsUseCase(auth_orphan_repo),
        "retry_auth_orphan": RetryAuthOrphanCleanupUseCase(
            DjangoUnitOfWork,
            auth_orphan_repo,
            gateway,
        ),
        "list_uni_admins": ListUniAdminsUseCase(account_repo, tenant_repo=tenant_repo),
        "provision_uni_admin": ProvisionTenantAdminUseCase(
            DjangoUnitOfWork,
            tenant_repo,
            account_repo,
            audit_repo,
            gateway,
        ),
        "list_provisioning_audit": ListProvisioningAuditLogsUseCase(audit_repo),
        "list_security_audit": ListSecurityAuditLogsUseCase(audit_repo),
        "list_strike_audit": ListStrikeAuditLogsUseCase(audit_repo),
        # PRD 4B University Governance
        "resolve_tenant": ResolveTenantUseCase(tenant_repo),
        "uni_update_tenant_settings": UniUpdateTenantSettingsUseCase(
            DjangoUnitOfWork,
            tenant_repo,
            audit_repo,
        ),
        "uni_list_canteens": ListCanteensUseCase(canteen_repo),
        "uni_create_canteen": CreateCanteenUseCase(DjangoUnitOfWork, canteen_repo, audit_repo),
        "uni_update_canteen": UpdateCanteenUseCase(DjangoUnitOfWork, canteen_repo, audit_repo),
        "uni_delete_canteen": DeleteCanteenUseCase(DjangoUnitOfWork, canteen_repo, audit_repo, gateway),
        "uni_complete_password_setup": CompleteFirstLoginPasswordSetupUseCase(
            DjangoUnitOfWork,
            account_repo,
            audit_repo,
            gateway,
        ),
        "update_account_phone_number": UpdateAccountPhoneNumberUseCase(
            DjangoUnitOfWork,
            account_repo,
        ),
        "uni_list_canteen_admins": ListCanteenAdminsUseCase(account_repo),
        "uni_provision_canteen_admin": ProvisionCanteenAdminUseCase(
            DjangoUnitOfWork,
            canteen_repo,
            account_repo,
            audit_repo,
            gateway,
        ),
        "uni_student_provisioning_template": GetStudentProvisioningTemplateUseCase(),
        "uni_bulk_import_students": BulkImportStudentsUseCase(
            DjangoUnitOfWork,
            tenant_repo,
            account_repo,
            audit_repo,
            gateway,
        ),
        "uni_list_users": ListUniUsersUseCase(account_repo),
        "uni_provision_user": ProvisionUniUserUseCase(
            DjangoUnitOfWork,
            account_repo,
            audit_repo,
            gateway,
        ),
        "mobile_login": MobileLoginUseCase(
            account_repo,
            tenant_repo,
            gateway,
            gateway,
        ),
        "refresh_token": RefreshTokenUseCase(
            account_repo,
            tenant_repo,
            gateway,
            gateway,
        ),
        "uni_list_strikes": ListStudentStrikesUseCase(account_repo),
        "uni_reset_strikes": ResetStudentStrikesUseCase(
            DjangoUnitOfWork,
            account_repo,
            audit_repo,
        ),
        "uni_query_audit": QueryTenantAuditUseCase(audit_repo),
        # PRD 1B (Consumer)
        "get_canteen_slots": GetCanteenSlotsUseCase(canteen_repo),
        "get_canteen_queue_status": GetCanteenQueueStatusUseCase(canteen_repo),
        "list_favorites": ListFavoritesUseCase(favorite_repo),
        "add_favorite": CreateFavoriteUseCase(DjangoUnitOfWork, favorite_repo, canteen_repo, menu_repo),
        "delete_favorite": RemoveFavoriteUseCase(DjangoUnitOfWork, favorite_repo),
        "place_order": place_order_uc,
        "reorder_preview": OneTapReorderPreviewUseCase(order_repo, favorite_repo, menu_repo, canteen_repo),
        "reorder_execute": OneTapReorderUseCase(order_repo, favorite_repo, menu_repo, canteen_repo, place_order_uc),
        "list_active_orders": ListActiveOrdersUseCase(order_repo),
        "list_order_history": ListOrderHistoryUseCase(order_repo),
        "cancel_order": CancelOrderUseCase(
            DjangoUnitOfWork,
            order_repo,
            menu_repo,
            inventory_repo,
            refund_use_case=refund_use_case,
        ),
        "request_collection_otp": RequestCollectionOTPUseCase(DjangoUnitOfWork, order_repo, audit_repo, otp_secret),
        "submit_reviews": SubmitItemReviewsUseCase(DjangoUnitOfWork, order_repo, review_repo),
        "register_device": RegisterDeviceTokenUseCase(account_repo),
        "dispatch_order_notification": dispatch_notification,
        # PRD 3B (Canteen Admin)
        "list_menu_items": ListMenuItemsUseCase(menu_repo, canteen_repo=canteen_repo),
        "upsert_menu_item": UpsertMenuItemUseCase(DjangoUnitOfWork, menu_repo, inventory_repo),
        "delete_menu_item": DeleteMenuItemUseCase(menu_repo),
        "get_canteen_schedule": GetCanteenScheduleUseCase(canteen_repo),
        "update_canteen_schedule": UpdateCanteenScheduleUseCase(DjangoUnitOfWork, canteen_repo),
        "get_canteen_tax_config": GetCanteenTaxConfigUseCase(canteen_repo),
        "update_canteen_tax_config": UpdateCanteenTaxConfigUseCase(DjangoUnitOfWork, canteen_repo),
        "list_inventory_products": ListInventoryProductsUseCase(inventory_repo),
        "create_inventory_product": CreateInventoryProductUseCase(DjangoUnitOfWork, inventory_repo),
        "list_inventory_ledger": ListInventoryLedgerUseCase(inventory_repo),
        "record_stock_movement": RecordStockMovementUseCase(DjangoUnitOfWork, inventory_repo, menu_repo),
        "record_daily_food": RecordDailyFoodUseCase(DjangoUnitOfWork, inventory_repo),
        "list_canteen_staff": ListCanteenStaffUseCase(account_repo),
        "provision_canteen_staff": ProvisionCanteenStaffUseCase(DjangoUnitOfWork, account_repo, audit_repo, gateway),
        "list_canteen_reviews": ListCanteenReviewsUseCase(review_repo),
        "reply_to_review": ReplyToItemReviewUseCase(DjangoUnitOfWork, review_repo),
        "mark_order_no_show": MarkOrderNoShowUseCase(
            DjangoUnitOfWork,
            order_repo,
            account_repo,
            notification_repo,
            pusher,
        ),
        "get_kitchen_queue": GetKitchenQueueUseCase(canteen_repo, order_repo),
        "transition_order_status": TransitionOrderStatusUseCase(
            DjangoUnitOfWork,
            order_repo,
            menu_repo,
            inventory_repo,
            dispatch_notification,
            refund_use_case=refund_use_case,
        ),
        "batch_prepare_orders": BatchPrepareOrders(
            DjangoUnitOfWork,
            order_repo,
            dispatch_notification,
        ),
        "broadcast_prep_delay": BroadcastPrepDelayAlert(
            DjangoUnitOfWork,
            order_repo,
            dispatch_notification,
        ),
        "release_expired_stock_holds": ReleaseExpiredStockHoldsUseCase(
            DjangoUnitOfWork,
            payment_intent_repo,
            menu_repo,
            inventory_repo,
        ),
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
