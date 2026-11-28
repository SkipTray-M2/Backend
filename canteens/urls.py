from django.urls import path
from canteens.views import (
    AssignCanteenAdminView,
    CanteenDetailUpdateView,
    CanteenListCreateView,
    CanteenStatusToggleView,
    CreateUniversityTenantView,
    TenantBrandingView,
)

app_name = "canteens"

urlpatterns = [
    path("tenants/", CreateUniversityTenantView.as_view(), name="tenant-create"),
    path("tenants/branding/", TenantBrandingView.as_view(), name="tenant-branding"),
    path("", CanteenListCreateView.as_view(), name="canteen-list-create"),
    path("<uuid:canteen_id>/", CanteenDetailUpdateView.as_view(), name="canteen-detail-update"),
    path("<uuid:canteen_id>/status/", CanteenStatusToggleView.as_view(), name="canteen-status"),
    path("<uuid:canteen_id>/assign-admin/", AssignCanteenAdminView.as_view(), name="canteen-assign-admin"),
]
