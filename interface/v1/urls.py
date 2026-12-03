"""URL routing for PRD 5B (/api/v1/) with optional trailing slash support."""

from __future__ import annotations

from django.urls import re_path

from interface.v1.accounts.admin_views import (
    CanteenStaffListView,
    ProvisionStaffView,
)
from interface.v1.accounts.consumer_views import (
    FavoriteDetailView,
    FavoritesView,
    RegisterDeviceView,
)
from interface.v1.canteens.admin_views import (
    CanteenMenuItemDetailView,
    CanteenMenuItemsView,
    CanteenScheduleView,
    CanteenTaxConfigView,
    DailyFoodView,
    InventoryLedgerView,
    InventoryMovementsView,
    InventoryProductsView,
)
from interface.v1.canteens.consumer_views import (
    CanteenQueueStatusView,
    CanteenSlotsView,
)
from interface.v1.canteens.quick_menu_views import (
    ItemSoldOutToggleView,
    ItemSpecialUpdateView,
)
from interface.v1.orders.admin_views import MarkOrderNoShowView
from interface.v1.orders.consumer_views import (
    ActiveOrdersView,
    CancelOrderView,
    PlaceOrderView,
    ReorderExecuteView,
    ReorderPreviewView,
    RequestCollectionOTPView,
)
from interface.v1.orders.handover_views import (
    OverrideCollectionView,
    ResetOTPView,
    VerifyPickupView,
)
from interface.v1.orders.kitchen_views import (
    AcceptOrderView,
    BroadcastDelayView,
    KitchenQueueView,
    MarkReadyView,
    RejectOrderView,
    StartPrepView,
)
from interface.v1.reviews.consumer_views import ReplyReviewView, SubmitReviewsView
from interface.v1.views import (
    PlatformMetricsView,
    ProvisioningAuditLogView,
    ProvisionUniAdminView,
    SecurityAuditLogView,
    SuperAdminMeView,
    TenantDeleteView,
    TenantListCreateView,
    TenantSettingsUpdateView,
    TenantStatusToggleView,
    UniAdminListView,
)

app_name = "v1"

_UUID = r"(?P<tenant_id>[0-9a-fA-F-]{36})"
_CANTEEN_UUID = r"(?P<canteen_id>[0-9a-fA-F-]{36})"
_FAVORITE_UUID = r"(?P<favorite_id>[0-9a-fA-F-]{36})"
_ITEM_UUID = r"(?P<item_id>[0-9a-fA-F-]{36})"
_ORDER_UUID = r"(?P<order_id>[0-9a-fA-F-]{36})"
_REVIEW_UUID = r"(?P<review_id>[0-9a-fA-F-]{36})"

urlpatterns = [
    re_path(
        r"^platform/metrics/?$", PlatformMetricsView.as_view(), name="platform-metrics"
    ),
    re_path(r"^tenants/?$", TenantListCreateView.as_view(), name="tenants-list-create"),
    re_path(
        rf"^tenants/{_UUID}/settings/?$",
        TenantSettingsUpdateView.as_view(),
        name="tenant-settings",
    ),
    re_path(
        rf"^tenants/{_UUID}/status/?$",
        TenantStatusToggleView.as_view(),
        name="tenant-status",
    ),
    re_path(rf"^tenants/{_UUID}/?$", TenantDeleteView.as_view(), name="tenant-delete"),
    re_path(r"^accounts/me/?$", SuperAdminMeView.as_view(), name="accounts-me"),
    re_path(
        r"^accounts/uni-admins/?$", UniAdminListView.as_view(), name="uni-admins-list"
    ),
    re_path(
        r"^accounts/provision-uni-admin/?$",
        ProvisionUniAdminView.as_view(),
        name="provision-uni-admin",
    ),
    re_path(
        r"^audit/provisioning/?$",
        ProvisioningAuditLogView.as_view(),
        name="audit-provisioning",
    ),
    re_path(
        r"^audit/security/?$", SecurityAuditLogView.as_view(), name="audit-security"
    ),
    # PRD 2B (Dev 4): Cryptographic Counter Handover & Live Kitchen Menu Controls
    re_path(
        r"^orders/verify-pickup/?$",
        VerifyPickupView.as_view(),
        name="orders-verify-pickup",
    ),
    re_path(
        rf"^orders/{_ORDER_UUID}/reset-otp/?$",
        ResetOTPView.as_view(),
        name="orders-reset-otp",
    ),
    re_path(
        rf"^orders/{_ORDER_UUID}/override-collection/?$",
        OverrideCollectionView.as_view(),
        name="orders-override-collection",
    ),
    re_path(
        rf"^canteens/items/{_ITEM_UUID}/special/?$",
        ItemSpecialUpdateView.as_view(),
        name="canteens-item-special",
    ),
    re_path(
        rf"^canteens/items/{_ITEM_UUID}/sold-out/?$",
        ItemSoldOutToggleView.as_view(),
        name="canteens-item-sold-out",
    ),
    # PRD 1B (Step 1): Smart Prep Slots & Live Queue Status
    re_path(
        rf"^canteens/{_CANTEEN_UUID}/slots/?$",
        CanteenSlotsView.as_view(),
        name="canteens-slots",
    ),
    re_path(
        rf"^canteens/{_CANTEEN_UUID}/queue-status/?$",
        CanteenQueueStatusView.as_view(),
        name="canteens-queue-status",
    ),
    # PRD 1B (Step 2): Consumer Favorites & Push Device Registration
    re_path(
        r"^favorites/?$",
        FavoritesView.as_view(),
        name="favorites",
    ),
    re_path(
        rf"^favorites/{_FAVORITE_UUID}/?$",
        FavoriteDetailView.as_view(),
        name="favorite-detail",
    ),
    re_path(
        r"^accounts/devices/?$",
        RegisterDeviceView.as_view(),
        name="accounts-devices",
    ),
    # PRD 1B (Step 3): Consumer Order Placement, Active Orders, and Cancellation
    re_path(
        r"^orders/?$",
        PlaceOrderView.as_view(),
        name="orders-place",
    ),
    re_path(
        r"^orders/active/?$",
        ActiveOrdersView.as_view(),
        name="orders-active",
    ),
    re_path(
        rf"^orders/{_ORDER_UUID}/cancel/?$",
        CancelOrderView.as_view(),
        name="orders-cancel",
    ),
    # PRD 1B (Step 4): Reorder, Request OTP, and Item Reviews
    re_path(
        r"^orders/reorder/preview/?$",
        ReorderPreviewView.as_view(),
        name="orders-reorder-preview",
    ),
    re_path(
        r"^orders/reorder/?$",
        ReorderExecuteView.as_view(),
        name="orders-reorder",
    ),
    re_path(
        rf"^orders/{_ORDER_UUID}/request-otp/?$",
        RequestCollectionOTPView.as_view(),
        name="orders-request-otp",
    ),
    re_path(
        r"^reviews/?$",
        SubmitReviewsView.as_view(),
        name="reviews-submit",
    ),
    # PRD 2B (Step 5): Staff Kitchen Queue, Transitions & Slot Delay Broadcast
    re_path(
        r"^orders/kitchen-queue/?$",
        KitchenQueueView.as_view(),
        name="orders-kitchen-queue",
    ),
    re_path(
        r"^orders/broadcast-delay/?$",
        BroadcastDelayView.as_view(),
        name="orders-broadcast-delay",
    ),
    re_path(
        rf"^orders/{_ORDER_UUID}/accept/?$",
        AcceptOrderView.as_view(),
        name="orders-accept",
    ),
    re_path(
        rf"^orders/{_ORDER_UUID}/reject/?$",
        RejectOrderView.as_view(),
        name="orders-reject",
    ),
    re_path(
        rf"^orders/{_ORDER_UUID}/start-prep/?$",
        StartPrepView.as_view(),
        name="orders-start-prep",
    ),
    re_path(
        rf"^orders/{_ORDER_UUID}/mark-ready/?$",
        MarkReadyView.as_view(),
        name="orders-mark-ready",
    ),
    # PRD 3B (Step 6): Canteen Administration & Operations Management
    re_path(
        rf"^canteens/{_CANTEEN_UUID}/items/?$",
        CanteenMenuItemsView.as_view(),
        name="admin-canteen-items",
    ),
    re_path(
        rf"^canteens/{_CANTEEN_UUID}/items/{_ITEM_UUID}/?$",
        CanteenMenuItemDetailView.as_view(),
        name="admin-canteen-item-detail",
    ),
    re_path(
        rf"^canteens/{_CANTEEN_UUID}/inventory/products/?$",
        InventoryProductsView.as_view(),
        name="admin-inv-products",
    ),
    re_path(
        rf"^canteens/{_CANTEEN_UUID}/inventory/ledger/?$",
        InventoryLedgerView.as_view(),
        name="admin-inv-ledger",
    ),
    re_path(
        rf"^canteens/{_CANTEEN_UUID}/inventory/movements/?$",
        InventoryMovementsView.as_view(),
        name="admin-inv-movements",
    ),
    re_path(
        rf"^canteens/{_CANTEEN_UUID}/inventory/daily-food/?$",
        DailyFoodView.as_view(),
        name="admin-inv-daily-food",
    ),
    re_path(
        rf"^canteens/{_CANTEEN_UUID}/schedule/?$",
        CanteenScheduleView.as_view(),
        name="admin-canteen-schedule",
    ),
    re_path(
        rf"^canteens/{_CANTEEN_UUID}/tax-config/?$",
        CanteenTaxConfigView.as_view(),
        name="admin-canteen-tax-config",
    ),
    re_path(
        r"^accounts/staff/?$",
        CanteenStaffListView.as_view(),
        name="admin-canteen-staff-list",
    ),
    re_path(
        r"^accounts/provision-staff/?$",
        ProvisionStaffView.as_view(),
        name="admin-canteen-provision-staff",
    ),
    re_path(
        rf"^reviews/{_REVIEW_UUID}/reply/?$",
        ReplyReviewView.as_view(),
        name="admin-review-reply",
    ),
    re_path(
        rf"^orders/{_ORDER_UUID}/no-show/?$",
        MarkOrderNoShowView.as_view(),
        name="admin-order-no-show",
    ),
]
