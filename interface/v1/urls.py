"""URL routing for PRD 1B, PRD 3B, and PRD 5B (/api/v1/) with optional trailing slash support."""

from __future__ import annotations

from django.urls import re_path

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
    FavoriteDetailView,
    FavoritesListCreateView,
    MarkOrderNoShowView,
    OrderPlaceView,
    PlatformMetricsView,
    ProvisionCanteenStaffView,
    ProvisioningAuditLogView,
    ProvisionUniAdminView,
    RegisterDeviceView,
    ReorderExecuteView,
    ReorderPreviewView,
    RequestCollectionOTPView,
    ReviewReplyView,
    ReviewsView,
    SecurityAuditLogView,
    SuperAdminMeView,
    TenantDeleteView,
    TenantListCreateView,
    TenantSettingsUpdateView,
    TenantStatusToggleView,
    UniAdminListView,
)

app_name = "v1"

_TENANT_UUID = r"(?P<tenant_id>[0-9a-fA-F-]{36})"
_CANTEEN_UUID = r"(?P<canteen_id>[0-9a-fA-F-]{36})"
_ITEM_UUID = r"(?P<item_id>[0-9a-fA-F-]{36})"
_ORDER_UUID = r"(?P<order_id>[0-9a-fA-F-]{36})"
_FAV_UUID = r"(?P<favorite_id>[0-9a-fA-F-]{36})"
_REVIEW_UUID = r"(?P<review_id>[0-9a-fA-F-]{36})"

urlpatterns = [
    # PRD 5B Super Admin
    re_path(r"^platform/metrics/?$", PlatformMetricsView.as_view(), name="platform-metrics"),
    re_path(r"^tenants/?$", TenantListCreateView.as_view(), name="tenants-list-create"),
    re_path(rf"^tenants/{_TENANT_UUID}/settings/?$", TenantSettingsUpdateView.as_view(), name="tenant-settings"),
    re_path(rf"^tenants/{_TENANT_UUID}/status/?$", TenantStatusToggleView.as_view(), name="tenant-status"),
    re_path(rf"^tenants/{_TENANT_UUID}/?$", TenantDeleteView.as_view(), name="tenant-delete"),
    re_path(r"^accounts/me/?$", SuperAdminMeView.as_view(), name="accounts-me"),
    re_path(r"^accounts/uni-admins/?$", UniAdminListView.as_view(), name="uni-admins-list"),
    re_path(r"^accounts/provision-uni-admin/?$", ProvisionUniAdminView.as_view(), name="provision-uni-admin"),
    re_path(r"^audit/provisioning/?$", ProvisioningAuditLogView.as_view(), name="audit-provisioning"),
    re_path(r"^audit/security/?$", SecurityAuditLogView.as_view(), name="audit-security"),
    # PRD 1B & PRD 3B Accounts
    re_path(r"^accounts/devices/?$", RegisterDeviceView.as_view(), name="accounts-devices"),
    re_path(r"^accounts/staff/?$", CanteenStaffListView.as_view(), name="accounts-staff"),
    re_path(r"^accounts/provision-staff/?$", ProvisionCanteenStaffView.as_view(), name="provision-staff"),
    # PRD 1B & PRD 3B Canteens
    re_path(rf"^canteens/{_CANTEEN_UUID}/slots/?$", CanteenSlotsView.as_view(), name="canteen-slots"),
    re_path(rf"^canteens/{_CANTEEN_UUID}/queue-status/?$", CanteenQueueStatusView.as_view(), name="canteen-queue-status"),
    re_path(rf"^canteens/{_CANTEEN_UUID}/items/?$", CanteenMenuItemsView.as_view(), name="canteen-items"),
    re_path(
        rf"^canteens/{_CANTEEN_UUID}/items/{_ITEM_UUID}/?$",
        CanteenMenuItemDetailView.as_view(),
        name="canteen-item-detail",
    ),
    re_path(
        rf"^canteens/{_CANTEEN_UUID}/inventory/products/?$",
        CanteenInventoryProductsView.as_view(),
        name="canteen-inventory-products",
    ),
    re_path(
        rf"^canteens/{_CANTEEN_UUID}/inventory/ledger/?$",
        CanteenInventoryLedgerView.as_view(),
        name="canteen-inventory-ledger",
    ),
    re_path(
        rf"^canteens/{_CANTEEN_UUID}/inventory/movements/?$",
        CanteenInventoryMovementsView.as_view(),
        name="canteen-inventory-movements",
    ),
    re_path(
        rf"^canteens/{_CANTEEN_UUID}/inventory/daily-food/?$",
        CanteenInventoryDailyFoodView.as_view(),
        name="canteen-inventory-daily-food",
    ),
    re_path(rf"^canteens/{_CANTEEN_UUID}/schedule/?$", CanteenScheduleView.as_view(), name="canteen-schedule"),
    re_path(rf"^canteens/{_CANTEEN_UUID}/tax-config/?$", CanteenTaxConfigView.as_view(), name="canteen-tax-config"),
    # PRD 1B Favorites
    re_path(r"^favorites/?$", FavoritesListCreateView.as_view(), name="favorites-list-create"),
    re_path(rf"^favorites/{_FAV_UUID}/?$", FavoriteDetailView.as_view(), name="favorite-detail"),
    # PRD 1B & PRD 3B Orders (static routes before UUID routes)
    re_path(r"^orders/reorder/preview/?$", ReorderPreviewView.as_view(), name="orders-reorder-preview"),
    re_path(r"^orders/reorder/?$", ReorderExecuteView.as_view(), name="orders-reorder"),
    re_path(r"^orders/active/?$", ActiveOrdersView.as_view(), name="orders-active"),
    re_path(rf"^orders/{_ORDER_UUID}/cancel/?$", CancelOrderView.as_view(), name="order-cancel"),
    re_path(rf"^orders/{_ORDER_UUID}/request-otp/?$", RequestCollectionOTPView.as_view(), name="order-request-otp"),
    re_path(rf"^orders/{_ORDER_UUID}/no-show/?$", MarkOrderNoShowView.as_view(), name="order-no-show"),
    re_path(r"^orders/?$", OrderPlaceView.as_view(), name="orders-place"),
    # PRD 1B & PRD 3B Reviews
    re_path(rf"^reviews/{_REVIEW_UUID}/reply/?$", ReviewReplyView.as_view(), name="review-reply"),
    re_path(r"^reviews/?$", ReviewsView.as_view(), name="reviews"),
]
