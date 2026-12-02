"""URL routing for PRD 5B (/api/v1/) with optional trailing slash support."""

from __future__ import annotations

from django.urls import re_path

from interface.v1.canteens.quick_menu_views import (
    ItemSoldOutToggleView,
    ItemSpecialUpdateView,
)
from interface.v1.orders.handover_views import (
    OverrideCollectionView,
    ResetOTPView,
    VerifyPickupView,
)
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
_ITEM_UUID = r"(?P<item_id>[0-9a-fA-F-]{36})"
_ORDER_UUID = r"(?P<order_id>[0-9a-fA-F-]{36})"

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
]
