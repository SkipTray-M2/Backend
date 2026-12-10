"""URL routing for /api/v1/payments/ endpoints."""

from __future__ import annotations

from django.urls import re_path
from django.views.decorators.csrf import csrf_exempt

from interface.v1.payments.admin_views import TenantPaymentIntentListView
from interface.v1.payments.views import (
    PaymentIntentCreateView,
    PaymentIntentStatusView,
    ZohoWebhookView,
)

app_name = "payments"

_INTENT_UUID = (
    r"(?P<intent_id>[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
)

_payment_intent_create_view = PaymentIntentCreateView.as_view()
_payment_intent_list_view = TenantPaymentIntentListView.as_view()


def payment_intents_dispatch(request, *args, **kwargs):
    """Dispatch GET/HEAD to admin ledger list and POST to consumer intent creation."""
    if request.method in ("GET", "HEAD"):
        return _payment_intent_list_view(request, *args, **kwargs)
    return _payment_intent_create_view(request, *args, **kwargs)


urlpatterns = [
    re_path(r"^intents/?$", payment_intents_dispatch, name="payment-intents"),
    re_path(
        rf"^intents/{_INTENT_UUID}/status/?$",
        PaymentIntentStatusView.as_view(),
        name="payment-intent-status",
    ),
    re_path(
        r"^webhooks/zoho/?$",
        csrf_exempt(ZohoWebhookView.as_view()),
        name="payment-zoho-webhook",
    ),
]
