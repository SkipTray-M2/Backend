"""URL routes for payment intent creation and status reconciliation."""

from __future__ import annotations

from django.urls import re_path

from interface.v1.payments.views import (
    PaymentIntentCreateView,
    PaymentIntentStatusView,
    ZohoWebhookView,
)

_INTENT_UUID = (
    r"(?P<intent_id>[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
)

urlpatterns = [
    re_path(r"^intents/?$", PaymentIntentCreateView.as_view(), name="payment-intents-create"),
    re_path(
        rf"^intents/{_INTENT_UUID}/status/?$",
        PaymentIntentStatusView.as_view(),
        name="payment-intent-status",
    ),
    re_path(r"^webhooks/zoho/?$", ZohoWebhookView.as_view(), name="payment-zoho-webhook"),
]
