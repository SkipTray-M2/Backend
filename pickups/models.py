import uuid
from django.db import models


class PickupTokenStatus(models.TextChoices):
    ACTIVE = "ACTIVE", "Active"
    VERIFIED = "VERIFIED", "Verified"
    EXPIRED = "EXPIRED", "Expired"
    CANCELLED = "CANCELLED", "Cancelled"


class PickupAction(models.TextChoices):
    ISSUED = "ISSUED", "Issued"
    VERIFIED = "VERIFIED", "Verified"
    FAILED_ATTEMPT = "FAILED_ATTEMPT", "Failed Attempt"
    EXPIRED = "EXPIRED", "Expired"


class PickupToken(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "tenants.Tenant",
        on_delete=models.CASCADE,
        related_name="pickup_tokens",
    )
    canteen = models.ForeignKey(
        "canteens.Canteen",
        on_delete=models.CASCADE,
        related_name="pickup_tokens",
    )
    order = models.OneToOneField(
        "orders.Order",
        on_delete=models.CASCADE,
        related_name="pickup_token_record",
    )
    otp_code = models.CharField(max_length=6)
    qr_payload = models.CharField(max_length=128, unique=True)
    status = models.CharField(
        max_length=16,
        choices=PickupTokenStatus.choices,
        default=PickupTokenStatus.ACTIVE,
    )
    expires_at = models.DateTimeField()
    verified_at = models.DateTimeField(null=True, blank=True)
    verified_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="verified_pickups",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "pickups_pickup_token"
        ordering = ["created_at"]
        indexes = [
            models.Index(fields=["tenant", "canteen", "status"]),
            models.Index(fields=["canteen", "otp_code", "status"]),
            models.Index(fields=["expires_at"]),
        ]

    def __str__(self) -> str:
        return f"Token {self.otp_code} ({self.status}) for Order {self.order_id}"


class PickupAuditLog(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "tenants.Tenant",
        on_delete=models.CASCADE,
        related_name="pickup_audit_logs",
    )
    pickup_token = models.ForeignKey(
        PickupToken,
        on_delete=models.CASCADE,
        related_name="audit_logs",
    )
    actor = models.ForeignKey(
        "accounts.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="pickup_audit_logs",
    )
    action = models.CharField(max_length=20, choices=PickupAction.choices)
    notes = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "pickups_pickup_audit_log"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["tenant", "pickup_token", "created_at"]),
        ]

    def __str__(self) -> str:
        return f"{self.action} on {self.pickup_token_id} at {self.created_at}"