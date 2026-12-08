"""URL routing for /api/v1/payments/ endpoints (BE1 asg - 4)."""

from __future__ import annotations

from django.urls import re_path

from interface.v1.payments.admin_views import TenantPaymentIntentListView

app_name = "payments"

urlpatterns = [
    re_path(
        r"^intents/?$",
        TenantPaymentIntentListView.as_view(),
        name="payment-intents",
    ),
]
