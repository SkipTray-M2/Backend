"""Tests for the Zoho webhook verification use case and endpoint."""

from __future__ import annotations

import hashlib
import hmac
import json
import time

from django.db import connection
from django.test import override_settings
from django.urls import path
from rest_framework import status
from rest_framework.test import APITestCase

from infrastructure.persistence.payment_models import PaymentWebhookEventModel
from interface.v1.payments.webhook_views import ZohoWebhookView

urlpatterns = [
    path("api/v1/payments/webhooks/zoho/", ZohoWebhookView.as_view()),
]

WEBHOOK_SECRET = "test-zoho-webhook-secret"
WEBHOOK_URL = "/api/v1/payments/webhooks/zoho/"


def _signature(raw_body: bytes, timestamp: int, secret: str = WEBHOOK_SECRET) -> str:
    signed_payload = f"{timestamp}.".encode("utf-8") + raw_body
    digest = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
    return f"t={timestamp},v={digest}"


@override_settings(
    ROOT_URLCONF=__name__,
    PAYMENT_WEBHOOK_SECRET=WEBHOOK_SECRET,
)
class ZohoWebhookApiTests(APITestCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        with connection.cursor() as cursor:
            if connection.vendor == "postgresql":
                cursor.execute(
                    """
                    CREATE TABLE payment_webhook_events (
                        id uuid PRIMARY KEY,
                        provider varchar(32) NOT NULL,
                        provider_event_id varchar(255) NOT NULL,
                        provider_order_id varchar(128) NOT NULL,
                        event_type varchar(128) NOT NULL,
                        raw_payload jsonb NOT NULL,
                        signature_valid boolean NOT NULL,
                        processed_at timestamptz,
                        UNIQUE (provider, provider_event_id)
                    )
                    """
                )
            else:
                cursor.execute(
                    """
                    CREATE TABLE payment_webhook_events (
                        id char(32) PRIMARY KEY,
                        provider varchar(32) NOT NULL,
                        provider_event_id varchar(255) NOT NULL,
                        provider_order_id varchar(128) NOT NULL,
                        event_type varchar(128) NOT NULL,
                        raw_payload text NOT NULL,
                        signature_valid boolean NOT NULL,
                        processed_at datetime,
                        UNIQUE (provider, provider_event_id)
                    )
                    """
                )

    @classmethod
    def tearDownClass(cls) -> None:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS payment_webhook_events")
        super().tearDownClass()

    def setUp(self) -> None:
        PaymentWebhookEventModel.objects.all().delete()

    def _post(self, raw_body: bytes, timestamp: int, signature: str | None = None):
        return self.client.generic(
            "POST",
            WEBHOOK_URL,
            data=raw_body,
            content_type="application/json",
            HTTP_X_ZOHO_WEBHOOK_SIGNATURE=signature or _signature(raw_body, timestamp),
        )

    def test_valid_signature_records_event_without_authentication(self) -> None:
        payload = {
            "provider_event_id": "evt_zoho_001",
            "provider_order_id": "order_001",
            "event_type": "payment.succeeded",
        }
        raw_body = json.dumps(payload, separators=(",", ":")).encode("utf-8")

        response = self._post(raw_body, int(time.time()))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.json(), {"received": True, "duplicate": False})
        event = PaymentWebhookEventModel.objects.get(
            provider="ZOHO_PAY",
            provider_event_id="evt_zoho_001",
        )
        self.assertEqual(event.provider_order_id, "order_001")
        self.assertEqual(event.raw_payload, payload)
        self.assertTrue(event.signature_valid)

    def test_signature_is_checked_against_exact_raw_request_bytes(self) -> None:
        raw_body = (
            b'{ "provider_event_id": "evt_raw", '
            b'"provider_order_id": "order_raw", "event_type": "payment.succeeded" }'
        )

        response = self._post(raw_body, int(time.time()))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(
            PaymentWebhookEventModel.objects.filter(provider_event_id="evt_raw").exists()
        )

    def test_invalid_or_stale_signature_returns_401_without_recording(self) -> None:
        raw_body = (
            b'{"provider_event_id":"evt_bad","event_type":"payment.succeeded"}'
        )
        now = int(time.time())

        invalid_response = self._post(
            raw_body,
            now,
            f"t={now},v=" + ("0" * 64),
        )
        stale_response = self._post(raw_body, now - 301)

        self.assertEqual(invalid_response.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(stale_response.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(PaymentWebhookEventModel.objects.count(), 0)

    def test_duplicate_provider_event_replay_returns_200_without_duplicate_row(self) -> None:
        raw_body = (
            b'{"provider_event_id":"evt_replay","event_type":"payment.succeeded"}'
        )
        timestamp = int(time.time())

        first_response = self._post(raw_body, timestamp)
        replay_response = self._post(raw_body, timestamp)

        self.assertEqual(first_response.status_code, status.HTTP_200_OK)
        self.assertEqual(replay_response.status_code, status.HTTP_200_OK)
        self.assertEqual(replay_response.json(), {"received": True, "duplicate": True})
        self.assertEqual(
            PaymentWebhookEventModel.objects.filter(
                provider="ZOHO_PAY",
                provider_event_id="evt_replay",
            ).count(),
            1,
        )

    def test_malformed_signed_payload_returns_400(self) -> None:
        raw_body = b"{not-json}"

        response = self._post(raw_body, int(time.time()))

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(PaymentWebhookEventModel.objects.count(), 0)

    def test_webhook_route_is_csrf_exempt(self) -> None:
        from django.urls import resolve

        route = resolve("/api/v1/payments/webhooks/zoho/", urlconf="config.urls")
        self.assertEqual(route.url_name, "zoho-payment-webhook")
        self.assertTrue(route.func.csrf_exempt)
