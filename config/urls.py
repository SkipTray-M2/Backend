from django.contrib import admin
from django.urls import include, path

from config.security import robots_txt_view, sitemap_xml_view

handler404 = "config.security.json_404_handler"

urlpatterns = [
    path("robots.txt", robots_txt_view, name="robots-txt"),
    path("sitemap.xml", sitemap_xml_view, name="sitemap-xml"),
    path("admin/", admin.site.urls),
    # Register each module as its PR merges:
    path("api/accounts/", include("accounts.urls")),
    path("api/accounts/", include(("accounts.urls", "accounts"), namespace="accounts")),
    path("api/canteens/", include("canteens.urls")),
    path("api/menu/", include("menu.urls")),
    path("api/orders/", include("orders.urls")),
    path("api/payments/", include("payments.urls")),
    path("api/v1/", include(("interface.v1.urls", "v1"), namespace="v1")),
    path("api/v1/pickups/", include("pickups.urls")),
]