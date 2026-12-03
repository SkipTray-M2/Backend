from django.contrib import admin
from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView

urlpatterns = [
    path("admin/", admin.site.urls),
    # OpenAPI / Swagger UI
    path("api/v1/schema/", SpectacularAPIView.as_view(), name="schema"),
    path("api/v1/docs/", SpectacularSwaggerView.as_view(url_name="schema"), name="swagger-ui"),
    # Register each module as its PR merges:
    # path("api/accounts/", include("accounts.urls")),
    path("api/canteens/", include("canteens.urls")),
    # path("api/menu/", include("menu.urls")),
    # path("api/orders/", include("orders.urls")),
    # path("api/payments/", include("payments.urls")),
]