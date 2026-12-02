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
    # Shared / PRD 4B University Governance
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
