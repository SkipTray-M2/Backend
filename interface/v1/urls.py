"""URL routing for PRD 5B (/api/v1/) with optional trailing slash support."""

from __future__ import annotations

from django.urls import re_path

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

urlpatterns = [
    re_path(r"^platform/metrics/?$", PlatformMetricsView.as_view(), name="platform-metrics"),
    re_path(r"^tenants/?$", TenantListCreateView.as_view(), name="tenants-list-create"),
    re_path(rf"^tenants/{_UUID}/settings/?$", TenantSettingsUpdateView.as_view(), name="tenant-settings"),
    re_path(rf"^tenants/{_UUID}/status/?$", TenantStatusToggleView.as_view(), name="tenant-status"),
    re_path(rf"^tenants/{_UUID}/?$", TenantDeleteView.as_view(), name="tenant-delete"),
    re_path(r"^accounts/me/?$", SuperAdminMeView.as_view(), name="accounts-me"),
    re_path(r"^accounts/uni-admins/?$", UniAdminListView.as_view(), name="uni-admins-list"),
    re_path(r"^accounts/provision-uni-admin/?$", ProvisionUniAdminView.as_view(), name="provision-uni-admin"),
    re_path(r"^audit/provisioning/?$", ProvisioningAuditLogView.as_view(), name="audit-provisioning"),
    re_path(r"^audit/security/?$", SecurityAuditLogView.as_view(), name="audit-security"),
]
