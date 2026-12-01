from django.urls import path

from accounts.views import (
    CampusRegisterView,
    MeView,
    ProvisionAdminView,
    SuspendUserView,
    TenantLoginView,
    TenantTokenRefreshView,
)

app_name = "accounts"

urlpatterns = [
    path("register/", CampusRegisterView.as_view(), name="register"),
    path("login/", TenantLoginView.as_view(), name="login"),
    path("token/refresh/", TenantTokenRefreshView.as_view(), name="token_refresh"),
    path("me/", MeView.as_view(), name="me"),
    path("provision-admin/", ProvisionAdminView.as_view(), name="provision-admin"),
    path("<uuid:user_id>/suspend/", SuspendUserView.as_view(), name="suspend-user"),
]