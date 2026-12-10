"""Zoho payment webhook endpoint."""

from __future__ import annotations

from django.conf import settings
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_exempt
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from application.payments.verify_zoho_webhook import VerifyZohoWebhookUseCase
from infrastructure.payments.webhook_repository import DjangoPaymentWebhookEventRepository


@method_decorator(csrf_exempt, name="dispatch")
class ZohoWebhookView(APIView):
    """POST /api/v1/payments/webhooks/zoho/ — verify and record a Zoho webhook."""

    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request) -> Response:
        raw_body = request.body
        signature = request.headers.get("X-Zoho-Webhook-Signature", "")
        is_new_event = VerifyZohoWebhookUseCase(
            DjangoPaymentWebhookEventRepository()
        ).execute(
            raw_body=raw_body,
            signature=signature,
            secret=getattr(settings, "PAYMENT_WEBHOOK_SECRET", "") or "",
        )
        return Response(
            {"received": True, "duplicate": not is_new_event},
            status=status.HTTP_200_OK,
        )
