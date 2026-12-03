from datetime import time
import uuid
from django.db import models


class Canteen(models.Model):
    """Represents a physical canteen belonging to a university tenant."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "tenants.Tenant",
        on_delete=models.CASCADE,
        related_name="canteens",
    )
    name = models.CharField(max_length=150)
    code = models.CharField(max_length=32, blank=True, default="")
    location_block = models.CharField(max_length=150, blank=True, default="")
    is_open = models.BooleanField(default=True)
    opening_time = models.TimeField(default=time(8, 0))
    closing_time = models.TimeField(default=time(20, 0))
    prep_buffer_minutes = models.PositiveIntegerField(default=10)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "canteens_canteen"
        ordering = ["name"]
        unique_together = ("tenant", "name")
        indexes = [
            models.Index(fields=["tenant", "is_active"]),
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.tenant.slug})"


class LunchSlotConfig(models.Model):
    """Default pickup slot configuration created per canteen."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    canteen = models.ForeignKey(
        Canteen,
        on_delete=models.CASCADE,
        related_name="lunch_slot_configs",
    )
    slot_label = models.CharField(max_length=64)
    start_time = models.TimeField()
    end_time = models.TimeField()
    max_capacity = models.PositiveIntegerField(default=50)
    is_enabled = models.BooleanField(default=True)

    class Meta:
        db_table = "lunch_slot_configs"
        unique_together = ("canteen", "slot_label")


class CanteenTaxConfig(models.Model):
    """Tax configuration created per canteen."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    canteen = models.OneToOneField(
        Canteen,
        on_delete=models.CASCADE,
        related_name="tax_config",
    )
    gst_percentage = models.DecimalField(max_digits=5, decimal_places=2, default=5.00)
    service_charge_percentage = models.DecimalField(max_digits=5, decimal_places=2, default=0.00)

    class Meta:
        db_table = "canteen_tax_configs"
