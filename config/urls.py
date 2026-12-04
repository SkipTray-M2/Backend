from django.contrib import admin
from django.http import JsonResponse
from django.urls import include, path

from tenants.governance import (
    AccountsMeV1View,
    AuditProvisioningV1View,
    AuditSecurityV1View,
    AuditStrikesV1View,
    CompletePasswordSetupV1View,
    CurrentTenantSettingsV1View,
    GovernanceCanteensV1View,
    GovernanceDeleteCanteenV1View,
    ProvisionCanteenAdminV1View,
    ResetStudentStrikesV1View,
    StudentStrikesListV1View,
)

def root_health_view(request):
    return JsonResponse(
        {
            "service": "SkipTray V2 Backend",
            "status": "ok",
            "api_prefix": "/api/v1/",
        }
    )


urlpatterns = [
    path("", root_health_view, name="root-health"),
    path("admin/", admin.site.urls),
    # PRD 4B University Governance (/api/v1/)
    path("api/v1/accounts/me", AccountsMeV1View.as_view(), name="v1-accounts-me"),
    path("api/v1/accounts/me/", AccountsMeV1View.as_view(), name="v1-accounts-me-slash"),
    path("api/v1/accounts/complete-password-setup", CompletePasswordSetupV1View.as_view(), name="v1-complete-password-setup"),
    path("api/v1/accounts/complete-password-setup/", CompletePasswordSetupV1View.as_view(), name="v1-complete-password-setup-slash"),
    path("api/v1/tenants/current/settings", CurrentTenantSettingsV1View.as_view(), name="v1-tenant-settings"),
    path("api/v1/tenants/current/settings/", CurrentTenantSettingsV1View.as_view(), name="v1-tenant-settings-slash"),
    path("api/v1/canteens/", GovernanceCanteensV1View.as_view(), name="v1-canteens"),
    path("api/v1/canteens/<uuid:canteen_id>", GovernanceDeleteCanteenV1View.as_view(), name="v1-canteen-delete"),
    path("api/v1/canteens/<uuid:canteen_id>/", GovernanceDeleteCanteenV1View.as_view(), name="v1-canteen-delete-slash"),
    path("api/v1/accounts/provision-canteen-admin", ProvisionCanteenAdminV1View.as_view(), name="v1-provision-canteen-admin"),
    path("api/v1/accounts/provision-canteen-admin/", ProvisionCanteenAdminV1View.as_view(), name="v1-provision-canteen-admin-slash"),
    path("api/v1/accounts/strikes", StudentStrikesListV1View.as_view(), name="v1-strikes-list"),
    path("api/v1/accounts/strikes/", StudentStrikesListV1View.as_view(), name="v1-strikes-list-slash"),
    path("api/v1/accounts/<uuid:user_id>/reset-strikes", ResetStudentStrikesV1View.as_view(), name="v1-reset-strikes"),
    path("api/v1/accounts/<uuid:user_id>/reset-strikes/", ResetStudentStrikesV1View.as_view(), name="v1-reset-strikes-slash"),
    path("api/v1/audit/provisioning", AuditProvisioningV1View.as_view(), name="v1-audit-provisioning"),
    path("api/v1/audit/provisioning/", AuditProvisioningV1View.as_view(), name="v1-audit-provisioning-slash"),
    path("api/v1/audit/strikes", AuditStrikesV1View.as_view(), name="v1-audit-strikes"),
    path("api/v1/audit/strikes/", AuditStrikesV1View.as_view(), name="v1-audit-strikes-slash"),
    path("api/v1/audit/security", AuditSecurityV1View.as_view(), name="v1-audit-security"),
    path("api/v1/audit/security/", AuditSecurityV1View.as_view(), name="v1-audit-security-slash"),
    # Register each module as its PR merges:
    # path("api/accounts/", include("accounts.urls")),
    path("api/canteens/", include("canteens.urls")),
    # path("api/menu/", include("menu.urls")),
    # path("api/orders/", include("orders.urls")),
    # path("api/payments/", include("payments.urls")),
]