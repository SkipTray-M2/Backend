from django.contrib import admin
from django.urls import include, path

from orders.views import TagItemAsSpecialView, ToggleItemSoldOutView

urlpatterns = [
    path("admin/", admin.site.urls),
    # Register each module as its PR merges:
    # path("api/accounts/", include("accounts.urls")),
    path("api/canteens/", include("canteens.urls")),
    path("api/v1/orders/", include("orders.urls")),
    path("api/v1/canteens/items/<uuid:item_id>/special", TagItemAsSpecialView.as_view(), name="item-special"),
    path("api/v1/canteens/items/<uuid:item_id>/special/", TagItemAsSpecialView.as_view(), name="item-special-slash"),
    path("api/v1/canteens/items/<uuid:item_id>/sold-out", ToggleItemSoldOutView.as_view(), name="item-sold-out"),
    path("api/v1/canteens/items/<uuid:item_id>/sold-out/", ToggleItemSoldOutView.as_view(), name="item-sold-out-slash"),
    # path("api/menu/", include("menu.urls")),
    # path("api/orders/", include("orders.urls")),
    # path("api/payments/", include("payments.urls")),
]