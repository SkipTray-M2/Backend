"""Unmanaged Django ORM models for payment intents and webhook events."""

from __future__ import annotations

import uuid

from django.db import models
from django.utils import timezone


class PaymentIntentModel(models.Model):
    """Unmanaged ORM model mapping the `payment_intents` table."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    tenant_id = models.UUIDField()
    canteen_id = models.UUIDField()
    user_id = models.UUIDField()
    idempotency_key = models.UUIDField()
    request_hash = models.CharField(max_length=128)
    cart_snapshot = models.JSONField(default=dict)
    pickup_slot = models.DateTimeField()
    amount_paise = models.IntegerField()
    currency = models.CharField(max_length=8, default="INR")
    provider = models.CharField(max_length=32)
    provider_order_id = models.CharField(max_length=128, unique=True)
    payment_session_id = models.CharField(max_length=255, blank=True, default="")
    upi_uri = models.TextField(blank=True, default="")
    payment_url = models.TextField(blank=True, default="")
    status = models.CharField(max_length=32, default="INITIATED")
    order_id = models.UUIDField(null=True, blank=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    transaction_reference_number = models.CharField(max_length=128, null=True, blank=True)
    expires_at = models.DateTimeField()
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        managed = False
        app_label = "infrastructure"
        db_table = "payment_intents"
        unique_together = (("user_id", "idempotency_key"),)


class PaymentWebhookEventModel(models.Model):
    """Unmanaged ORM model mapping the `payment_webhook_events` table."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    provider = models.CharField(max_length=32)
    provider_event_id = models.CharField(max_length=255)
    provider_order_id = models.CharField(max_length=128, blank=True, default="")
    event_type = models.CharField(max_length=128)
    raw_payload = models.JSONField(default=dict)
    signature_valid = models.BooleanField(default=False)
    processed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        managed = False
        db_table = "payment_webhook_events"
        unique_together = (("provider", "provider_event_id"),)

