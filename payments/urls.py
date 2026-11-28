from django.urls import path

from payments.views import (
    InitiatePaymentView,
    PaymentHistoryListView,
    PaymentWebhookView,
    RefundOrderView,
    VerifyPaymentView,
)

app_name = "payments"

urlpatterns = [
    path("initiate/", InitiatePaymentView.as_view(), name="payment-initiate"),
    path("verify/", VerifyPaymentView.as_view(), name="payment-verify"),
    path("webhook/", PaymentWebhookView.as_view(), name="payment-webhook"),
    path("orders/<uuid:order_id>/refund/", RefundOrderView.as_view(), name="order-refund"),
    path("history/", PaymentHistoryListView.as_view(), name="payment-history"),
]
