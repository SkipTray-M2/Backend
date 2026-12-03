import uuid
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone


class Canteen(models.Model):
    """Represents a physical canteen belonging to a university tenant."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "tenants.Tenant",
        on_delete=models.CASCADE,
        related_name="canteens",
    )
    name = models.CharField(max_length=150)
    location_block = models.CharField(max_length=150, blank=True, default="")
    is_open = models.BooleanField(default=True)
    opening_time = models.TimeField()
    closing_time = models.TimeField()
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


class MenuItem(models.Model):
    """Represents a menu item belonging to a canteen."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "tenants.Tenant",
        on_delete=models.CASCADE,
        related_name="menu_items",
    )
    canteen = models.ForeignKey(
        Canteen,
        on_delete=models.CASCADE,
        related_name="menu_items",
    )
    name = models.CharField(max_length=150)
    price = models.DecimalField(max_digits=10, decimal_places=2)
    is_veg = models.BooleanField(default=True)
    prep_time_minutes = models.PositiveIntegerField(default=10)
    is_sold_out = models.BooleanField(default=False)
    is_special = models.BooleanField(default=False)
    special_tag = models.CharField(max_length=32, blank=True, default="")
    special_expires_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "menu_items"
        ordering = ["name"]
        indexes = [
            models.Index(fields=["canteen", "is_sold_out"]),
        ]

    def set_special(
        self,
        is_special: bool,
        special_tag: str | None = None,
        special_expires_at=None,
        now_utc=None,
    ) -> None:
        now = now_utc or timezone.now()
        if is_special:
            tag = (special_tag or "").strip()
            if not tag or len(tag) > 32:
                raise ValidationError(
                    "special_tag must be non-empty and at most 32 characters when enabling a special."
                )
            if special_expires_at is not None and special_expires_at <= now:
                raise ValidationError(
                    "special_expires_at must be in the future."
                )
            self.is_special = True
            self.special_tag = tag
            self.special_expires_at = special_expires_at
        else:
            self.is_special = False
            self.special_tag = ""
            self.special_expires_at = None

    def set_sold_out(self, is_sold_out: bool) -> None:
        self.is_sold_out = bool(is_sold_out)

    def __str__(self) -> str:
        return f"{self.name} ({self.canteen.name})"


class InventoryProduct(models.Model):
    """Tracks stock for a menu item."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    menu_item = models.OneToOneField(
        MenuItem,
        on_delete=models.CASCADE,
        related_name="inventory",
    )
    current_stock = models.PositiveIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "inv_products"

    def __str__(self) -> str:
        return f"{self.menu_item.name}: {self.current_stock}"
