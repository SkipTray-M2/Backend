from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    # Register each module as its PR merges:
    path("api/accounts/", include("accounts.urls")),
    path("api/accounts/", include(("accounts.urls", "accounts"), namespace="accounts")),
    path("api/canteens/", include("canteens.urls")),
    path("api/menu/", include("menu.urls")),
    path("api/orders/", include("orders.urls")),
    path("api/payments/", include("payments.urls")),
    path("api/v1/pickups/", include("pickups.urls")),
]