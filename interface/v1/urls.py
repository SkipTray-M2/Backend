"""URL routing for PRD 5B and PRD 4B (/api/v1/) with optional trailing slash support."""

from __future__ import annotations

from django.urls import re_path

from interface.api.v1.uni_admin.account_views import (
    AccountMeView,
    CompletePasswordSetupView,
    ProvisionCanteenAdminView,
    ResetStudentStrikesView,
    StudentStrikeListView,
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
from interface.api.v1.uni_admin.tenant_settings_views import CurrentTenantSettingsView
from interface.v1.canteen_admin.config_views import CanteenScheduleView, CanteenTaxConfigView
from interface.v1.canteen_admin.feedback_noshow_views import (
    CanteenReviewListView,
    MarkOrderNoShowView,
    ReplyReviewView,
)
from interface.v1.canteen_admin.inventory_views import (
    DailyFoodRecordView,
    InventoryLedgerView,
    InventoryMovementCreateView,
    InventoryProductListCreateView,
)
from interface.v1.canteen_admin.menu_views import CanteenMenuDetailView, CanteenMenuListCreateView
from interface.v1.canteen_admin.staff_views import CanteenStaffListView, ProvisionStaffView
from interface.v1.views import (
    PlatformMetricsView,
    TenantDeleteView,
    TenantListCreateView,
    TenantSettingsUpdateView,
    TenantStatusToggleView,
    UniAdminListView,
    ProvisionUniAdminView,
)

app_name = "v1"

_UUID = r"(?P<tenant_id>[0-9a-fA-F-]{36})"
_CANTEEN_UUID = r"(?P<canteen_id>[0-9a-fA-F-]{36})"
_ITEM_UUID = r"(?P<item_id>[0-9a-fA-F-]{36})"
_REVIEW_UUID = r"(?P<review_id>[0-9a-fA-F-]{36})"
_ORDER_UUID = r"(?P<order_id>[0-9a-fA-F-]{36})"
_USER_UUID = r"(?P<user_id>[0-9a-fA-F-]{36})"

urlpatterns = [
    # PRD 5B Super Admin Control Plane
    re_path(r"^platform/metrics/?$", PlatformMetricsView.as_view(), name="platform-metrics"),
    re_path(r"^tenants/?$", TenantListCreateView.as_view(), name="tenants-list-create"),
    re_path(rf"^tenants/{_UUID}/settings/?$", TenantSettingsUpdateView.as_view(), name="tenant-settings"),
    re_path(rf"^tenants/{_UUID}/status/?$", TenantStatusToggleView.as_view(), name="tenant-status"),
    re_path(rf"^tenants/{_UUID}/?$", TenantDeleteView.as_view(), name="tenant-delete"),
    re_path(r"^accounts/uni-admins/?$", UniAdminListView.as_view(), name="uni-admins-list"),
    re_path(r"^accounts/provision-uni-admin/?$", ProvisionUniAdminView.as_view(), name="provision-uni-admin"),
    # PRD 3B: Canteen Administration Backend
    re_path(rf"^canteens/{_CANTEEN_UUID}/items/?$", CanteenMenuListCreateView.as_view(), name="canteen-items"),
    re_path(rf"^canteens/{_CANTEEN_UUID}/items/{_ITEM_UUID}/?$", CanteenMenuDetailView.as_view(), name="canteen-item-detail"),
    re_path(rf"^canteens/{_CANTEEN_UUID}/inventory/products/?$", InventoryProductListCreateView.as_view(), name="canteen-inv-products"),
    re_path(rf"^canteens/{_CANTEEN_UUID}/inventory/ledger/?$", InventoryLedgerView.as_view(), name="canteen-inv-ledger"),
    re_path(rf"^canteens/{_CANTEEN_UUID}/inventory/movements/?$", InventoryMovementCreateView.as_view(), name="canteen-inv-movements"),
    re_path(rf"^canteens/{_CANTEEN_UUID}/inventory/daily-food/?$", DailyFoodRecordView.as_view(), name="canteen-inv-daily-food"),
    re_path(rf"^canteens/{_CANTEEN_UUID}/schedule/?$", CanteenScheduleView.as_view(), name="canteen-schedule"),
    re_path(rf"^canteens/{_CANTEEN_UUID}/tax-config/?$", CanteenTaxConfigView.as_view(), name="canteen-tax-config"),
    re_path(r"^accounts/staff/?$", CanteenStaffListView.as_view(), name="canteen-staff-list"),
    re_path(r"^accounts/provision-staff/?$", ProvisionStaffView.as_view(), name="canteen-provision-staff"),
    re_path(r"^reviews/?$", CanteenReviewListView.as_view(), name="canteen-reviews-list"),
    re_path(rf"^reviews/{_REVIEW_UUID}/reply/?$", ReplyReviewView.as_view(), name="canteen-review-reply"),
    re_path(rf"^orders/{_ORDER_UUID}/no-show/?$", MarkOrderNoShowView.as_view(), name="canteen-order-no-show"),
    # Shared / PRD 4B University Governance (Unified audit views preserve 5B SUPER_ADMIN + 4B UNI_ADMIN)
    re_path(r"^accounts/me/?$", AccountMeView.as_view(), name="accounts-me"),
    re_path(r"^accounts/complete-password-setup/?$", CompletePasswordSetupView.as_view(), name="complete-password-setup"),
    re_path(r"^accounts/provision-canteen-admin/?$", ProvisionCanteenAdminView.as_view(), name="provision-canteen-admin"),
    re_path(r"^accounts/strikes/?$", StudentStrikeListView.as_view(), name="accounts-strikes"),
    re_path(rf"^accounts/{_USER_UUID}/reset-strikes/?$", ResetStudentStrikesView.as_view(), name="reset-strikes"),
    re_path(r"^tenants/current/settings/?$", CurrentTenantSettingsView.as_view(), name="current-tenant-settings"),
    re_path(r"^canteens/?$", CanteenListCreateView.as_view(), name="canteens-list-create"),
    re_path(rf"^canteens/{_CANTEEN_UUID}/?$", CanteenDeleteView.as_view(), name="canteen-delete"),
    re_path(r"^audit/provisioning/?$", UnifiedProvisioningAuditView.as_view(), name="audit-provisioning"),
    re_path(r"^audit/strikes/?$", UniStrikeAuditView.as_view(), name="audit-strikes"),
    re_path(r"^audit/security/?$", UnifiedSecurityAuditView.as_view(), name="audit-security"),
]
