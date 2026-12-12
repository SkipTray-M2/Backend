"""URL routing for PRD 5B, PRD 4B, PRD 3B, PRD 2B, and PRD 1B (/api/v1/) with optional trailing slash support."""

from __future__ import annotations

from django.http import JsonResponse
from django.urls import include, re_path
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from interface.api.v1.accounts.device_views import RegisterDeviceView
from interface.api.v1.favorites.views import (
    FavoriteDetailView,
    FavoritesListCreateView,
)
from interface.api.v1.orders.kitchen_views import (
    BatchPrepareOrdersView,
    BroadcastPrepDelayView,
    KitchenQueueView,
    OrderStatusTransitionView,
)
from interface.api.v1.orders.reorder_otp_views import RequestCollectionOTPView
from interface.api.v1.reviews.consumer_views import ConsumerReviewsView
from interface.api.v1.uni_admin.account_views import (
    AccountMeView,
    CanteenAdminListView,
    CompletePasswordSetupView,
    ProvisionCanteenAdminView,
    ResetStudentStrikesView,
    StudentStrikeListView,
    UniAdminUsersView,
)
from interface.api.v1.uni_admin.audit_views import (
    UnifiedProvisioningAuditView,
    UnifiedSecurityAuditView,
    UniStrikeAuditView,
)
from interface.api.v1.uni_admin.canteen_views import (
    CanteenDeleteView,
    CanteenListCreateView,
)
from interface.api.v1.uni_admin.student_provisioning_views import (
    StudentProvisioningImportView,
    StudentProvisioningTemplateView,
)
from interface.api.v1.uni_admin.tenant_settings_views import CurrentTenantSettingsView
from interface.v1.auth_views import (
    MobileLoginView,
    TokenRefreshView,
)
from interface.v1.canteens.quick_menu_views import (
    ItemSoldOutToggleView,
    ItemSpecialUpdateView,
)
from interface.v1.orders.handover_views import (
    OverrideCollectionView,
    ResetOTPView,
    VerifyPickupView,
)
from interface.v1.orders.views import OrderPlaceView
from interface.v1.views import (
    ActiveOrdersView,
    CancelOrderView,
    CanteenInventoryDailyFoodView,
    CanteenInventoryLedgerView,
    CanteenInventoryMovementsView,
    CanteenInventoryProductsView,
    CanteenMenuItemDetailView,
    CanteenMenuItemsView,
    CanteenQueueStatusView,
    CanteenScheduleView,
    CanteenSlotsView,
    CanteenStaffListView,
    CanteenTaxConfigView,
    MarkOrderNoShowView,
    OrderHistoryView,
    PlatformMetricsView,
    ProvisionCanteenStaffView,
    ProvisioningAuditLogView,
    ProvisionUniAdminView,
    ReorderExecuteView,
    ReorderPreviewView,
    RetryAuthOrphanView,
    ReviewReplyView,
    ReviewsView,
    SecurityAuditLogView,
    StrikeAuditLogView,
    AuthOrphanAuditLogView,
    SuperAdminOverviewView,
    SuperAdminTenantDetailView,
    SuperAdminTenantsView,
    SuperAdminTenantUniAdminsView,
    TenantDeleteView,
    TenantListCreateView,
    TenantSettingsUpdateView,
    TenantStatusToggleView,
    UniAdminListView,
)

app_name = "v1"

_UUID = r"(?P<tenant_id>[0-9a-fA-F-]{36})"
_CANTEEN_UUID = r"(?P<canteen_id>[0-9a-fA-F-]{36})"
_ITEM_UUID = r"(?P<item_id>[0-9a-fA-F-]{36})"
_REVIEW_UUID = r"(?P<review_id>[0-9a-fA-F-]{36})"
_ORDER_UUID = r"(?P<order_id>[0-9a-fA-F-]{36})"
_USER_UUID = r"(?P<user_id>[0-9a-fA-F-]{36})"
_FAV_UUID = r"(?P<favorite_id>[0-9a-fA-F-]{36})"
_ORPHAN_UUID = r"(?P<orphan_id>[0-9a-fA-F-]{36})"


@csrf_exempt
def _reviews_endpoint(request, *args, **kwargs):
    if request.method == "POST":
        return ConsumerReviewsView.as_view()(request, *args, **kwargs)
    return ReviewsView.as_view()(request, *args, **kwargs)


@require_http_methods(["GET", "HEAD"])
def health_check_view(_request):
    """Lightweight unauthenticated health check for Render and cold-start wakeups."""
    return JsonResponse({"status": "ok"})


urlpatterns = [
    re_path(r"^health/?$", health_check_view, name="health-check"),
    # PRD 5B Super Admin Control Plane
    re_path(r"^platform/metrics/?$", PlatformMetricsView.as_view(), name="platform-metrics"),
    re_path(r"^platform/audit/provisioning/?$", ProvisioningAuditLogView.as_view(), name="platform-audit-provisioning"),
    re_path(r"^platform/audit/strikes/?$", StrikeAuditLogView.as_view(), name="platform-audit-strikes"),
    re_path(r"^platform/audit/security/?$", SecurityAuditLogView.as_view(), name="platform-audit-security"),
    re_path(r"^platform/audit/auth-orphans/?$", AuthOrphanAuditLogView.as_view(), name="platform-audit-auth-orphans"),
    re_path(rf"^platform/audit/auth-orphans/{_ORPHAN_UUID}/retry/?$", RetryAuthOrphanView.as_view(), name="platform-audit-auth-orphan-retry"),
    re_path(r"^tenants/?$", TenantListCreateView.as_view(), name="tenants-list-create"),
    re_path(rf"^tenants/{_UUID}/settings/?$", TenantSettingsUpdateView.as_view(), name="tenant-settings"),
    re_path(rf"^tenants/{_UUID}/status/?$", TenantStatusToggleView.as_view(), name="tenant-status"),
    re_path(rf"^tenants/{_UUID}/?$", TenantDeleteView.as_view(), name="tenant-delete"),
    re_path(r"^accounts/uni-admins/?$", UniAdminListView.as_view(), name="uni-admins-list"),
    re_path(r"^accounts/provision-uni-admin/?$", ProvisionUniAdminView.as_view(), name="provision-uni-admin"),
    # PRD 5B /api/v1/super-admin/* Control Plane aliases
    re_path(r"^super-admin/overview/?$", SuperAdminOverviewView.as_view(), name="super-admin-overview"),
    re_path(r"^super-admin/tenants/?$", SuperAdminTenantsView.as_view(), name="super-admin-tenants"),
    re_path(rf"^super-admin/tenants/{_UUID}/?$", SuperAdminTenantDetailView.as_view(), name="super-admin-tenant-detail"),
    re_path(rf"^super-admin/tenants/{_UUID}/uni-admins/?$", SuperAdminTenantUniAdminsView.as_view(), name="super-admin-tenant-uni-admins"),
    # PRD 3B: Canteen Administration Backend (v2 schema compliant)
    re_path(rf"^canteens/{_CANTEEN_UUID}/items/?$", CanteenMenuItemsView.as_view(), name="canteen-items"),
    re_path(rf"^canteens/{_CANTEEN_UUID}/items/{_ITEM_UUID}/?$", CanteenMenuItemDetailView.as_view(), name="canteen-item-detail"),
    re_path(rf"^canteens/{_CANTEEN_UUID}/inventory/products/?$", CanteenInventoryProductsView.as_view(), name="canteen-inv-products"),
    re_path(rf"^canteens/{_CANTEEN_UUID}/inventory/ledger/?$", CanteenInventoryLedgerView.as_view(), name="canteen-inv-ledger"),
    re_path(rf"^canteens/{_CANTEEN_UUID}/inventory/movements/?$", CanteenInventoryMovementsView.as_view(), name="canteen-inv-movements"),
    re_path(rf"^canteens/{_CANTEEN_UUID}/inventory/daily-food/?$", CanteenInventoryDailyFoodView.as_view(), name="canteen-inv-daily-food"),
    re_path(rf"^canteens/{_CANTEEN_UUID}/schedule/?$", CanteenScheduleView.as_view(), name="canteen-schedule"),
    re_path(rf"^canteens/{_CANTEEN_UUID}/tax-config/?$", CanteenTaxConfigView.as_view(), name="canteen-tax-config"),
    re_path(r"^accounts/staff/?$", CanteenStaffListView.as_view(), name="canteen-staff-list"),
    re_path(r"^accounts/provision-staff/?$", ProvisionCanteenStaffView.as_view(), name="canteen-provision-staff"),
    re_path(r"^reviews/?$", _reviews_endpoint, name="reviews"),
    re_path(rf"^reviews/{_REVIEW_UUID}/reply/?$", ReviewReplyView.as_view(), name="canteen-review-reply"),
    # PRD 2B: Live Kitchen Menu Controls & Kitchen Queue / Handover
    re_path(rf"^canteens/items/{_ITEM_UUID}/special/?$", ItemSpecialUpdateView.as_view(), name="canteens-item-special"),
    re_path(rf"^canteens/items/{_ITEM_UUID}/sold-out/?$", ItemSoldOutToggleView.as_view(), name="canteens-item-sold-out"),
    re_path(r"^orders/kitchen-queue/?$", KitchenQueueView.as_view(), name="orders-kitchen-queue"),
    re_path(r"^orders/batch-prepare/?$", BatchPrepareOrdersView.as_view(), name="orders-batch-prepare"),
    re_path(r"^orders/broadcast-delay/?$", BroadcastPrepDelayView.as_view(), name="orders-broadcast-delay"),
    re_path(r"^orders/verify-pickup/?$", VerifyPickupView.as_view(), name="orders-verify-pickup"),
    re_path(rf"^orders/{_ORDER_UUID}/status/?$", OrderStatusTransitionView.as_view(), name="canteen-order-status"),
    re_path(rf"^orders/{_ORDER_UUID}/reset-otp/?$", ResetOTPView.as_view(), name="orders-reset-otp"),
    re_path(rf"^orders/{_ORDER_UUID}/override-collection/?$", OverrideCollectionView.as_view(), name="orders-override-collection"),
    re_path(rf"^orders/{_ORDER_UUID}/no-show/?$", MarkOrderNoShowView.as_view(), name="canteen-order-no-show"),
    # Shared / PRD 4B University Governance (Unified audit views preserve 5B SUPER_ADMIN + 4B UNI_ADMIN)
    re_path(r"^accounts/me/?$", AccountMeView.as_view(), name="accounts-me"),
    re_path(r"^accounts/complete-password-setup/?$", CompletePasswordSetupView.as_view(), name="complete-password-setup"),
    re_path(r"^accounts/canteen-admins/?$", CanteenAdminListView.as_view(), name="canteen-admins-list"),
    re_path(r"^accounts/provision-canteen-admin/?$", ProvisionCanteenAdminView.as_view(), name="provision-canteen-admin"),
    re_path(r"^accounts/strikes/?$", StudentStrikeListView.as_view(), name="accounts-strikes"),
    re_path(rf"^accounts/{_USER_UUID}/reset-strikes/?$", ResetStudentStrikesView.as_view(), name="reset-strikes"),
    re_path(r"^tenants/current/settings/?$", CurrentTenantSettingsView.as_view(), name="current-tenant-settings"),
    re_path(r"^canteens/?$", CanteenListCreateView.as_view(), name="canteens-list-create"),
    re_path(rf"^canteens/{_CANTEEN_UUID}/?$", CanteenDeleteView.as_view(), name="canteen-delete"),
    re_path(r"^audit/provisioning/?$", UnifiedProvisioningAuditView.as_view(), name="audit-provisioning"),
    re_path(r"^audit/strikes/?$", UniStrikeAuditView.as_view(), name="audit-strikes"),
    re_path(r"^audit/security/?$", UnifiedSecurityAuditView.as_view(), name="audit-security"),
    re_path(
        r"^uni-admin/students/provisioning/template/?$",
        StudentProvisioningTemplateView.as_view(),
        name="uni-admin-student-provisioning-template",
    ),
    re_path(
        r"^uni-admin/students/provisioning/import/?$",
        StudentProvisioningImportView.as_view(),
        name="uni-admin-student-provisioning-import",
    ),
    re_path(
        r"^uni-admin/users/?$",
        UniAdminUsersView.as_view(),
        name="uni-admin-users",
    ),
    re_path(
        r"^auth/login/?$",
        MobileLoginView.as_view(),
        name="auth-login",
    ),
    re_path(
        r"^auth/refresh/?$",
        TokenRefreshView.as_view(),
        name="auth-refresh",
    ),
    # PRD 1B Consumer Backend
    re_path(r"^accounts/devices/?$", RegisterDeviceView.as_view(), name="accounts-devices"),
    re_path(rf"^canteens/{_CANTEEN_UUID}/slots/?$", CanteenSlotsView.as_view(), name="canteen-slots"),
    re_path(rf"^canteens/{_CANTEEN_UUID}/queue-status/?$", CanteenQueueStatusView.as_view(), name="canteen-queue-status"),
    re_path(r"^favorites/?$", FavoritesListCreateView.as_view(), name="favorites-list-create"),
    re_path(rf"^favorites/{_FAV_UUID}/?$", FavoriteDetailView.as_view(), name="favorite-detail"),
    re_path(r"^orders/reorder/preview/?$", ReorderPreviewView.as_view(), name="orders-reorder-preview"),
    re_path(r"^orders/reorder/?$", ReorderExecuteView.as_view(), name="orders-reorder"),
    re_path(r"^orders/active/?$", ActiveOrdersView.as_view(), name="orders-active"),
    re_path(r"^orders/history/?$", OrderHistoryView.as_view(), name="orders-history"),
    re_path(rf"^orders/{_ORDER_UUID}/cancel/?$", CancelOrderView.as_view(), name="order-cancel"),
    re_path(rf"^orders/{_ORDER_UUID}/request-otp/?$", RequestCollectionOTPView.as_view(), name="order-request-otp"),
    re_path(r"^orders/?$", OrderPlaceView.as_view(), name="orders-place"),
    # PRD 6B - BE 1: Payment Intents & Status APIs
    re_path(r"^payments/", include("interface.v1.payments.urls")),
]
