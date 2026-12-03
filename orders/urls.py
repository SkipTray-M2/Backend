from django.urls import path

from orders.views import (
    BatchPrepareOrdersView,
    BroadcastDelayAlertView,
    KitchenQueueView,
    ManualCollectionOverrideView,
    OrderStatusTransitionView,
    ResetOTPAttemptsView,
    VerifyPickupOTPView,
)

app_name = "orders"

urlpatterns = [
    path("kitchen-queue", KitchenQueueView.as_view(), name="kitchen-queue"),
    path("kitchen-queue/", KitchenQueueView.as_view(), name="kitchen-queue-slash"),
    path("<uuid:order_id>/status", OrderStatusTransitionView.as_view(), name="order-status"),
    path("<uuid:order_id>/status/", OrderStatusTransitionView.as_view(), name="order-status-slash"),
    path("batch-prepare", BatchPrepareOrdersView.as_view(), name="batch-prepare"),
    path("batch-prepare/", BatchPrepareOrdersView.as_view(), name="batch-prepare-slash"),
    path("broadcast-delay", BroadcastDelayAlertView.as_view(), name="broadcast-delay"),
    path("broadcast-delay/", BroadcastDelayAlertView.as_view(), name="broadcast-delay-slash"),
    path("verify-pickup", VerifyPickupOTPView.as_view(), name="verify-pickup"),
    path("verify-pickup/", VerifyPickupOTPView.as_view(), name="verify-pickup-slash"),
    path("<uuid:order_id>/reset-otp", ResetOTPAttemptsView.as_view(), name="reset-otp"),
    path("<uuid:order_id>/reset-otp/", ResetOTPAttemptsView.as_view(), name="reset-otp-slash"),
    path("<uuid:order_id>/override-collection", ManualCollectionOverrideView.as_view(), name="override-collection"),
    path("<uuid:order_id>/override-collection/", ManualCollectionOverrideView.as_view(), name="override-collection-slash"),
]
