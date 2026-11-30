from django.urls import path

from .views import (
    CanteenOrderQueueView,
    CartItemAddView,
    CartView,
    CheckoutView,
    MarkNoShowView,
    MyOrdersView,
    OrderStatusUpdateView,
    VerifyPickupView,
)

app_name = "orders"

urlpatterns = [
    path("cart/", CartView.as_view(), name="cart-detail"),
    path("cart/items/", CartItemAddView.as_view(), name="cart-item-add"),
    path("checkout/", CheckoutView.as_view(), name="checkout"),
    path("my-orders/", MyOrdersView.as_view(), name="my-orders"),
    path(
        "canteen/<uuid:canteen_id>/queue/",
        CanteenOrderQueueView.as_view(),
        name="canteen-order-queue",
    ),
    path(
        "<uuid:order_id>/status/",
        OrderStatusUpdateView.as_view(),
        name="order-status-update",
    ),
    path(
        "canteen/<uuid:canteen_id>/verify-pickup/",
        VerifyPickupView.as_view(),
        name="verify-pickup",
    ),
    path(
        "<uuid:order_id>/no-show/",
        MarkNoShowView.as_view(),
        name="order-no-show",
    ),
]
