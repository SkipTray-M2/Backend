import uuid
from decimal import Decimal

from django.db import models


class FoodType(models.TextChoices):
    VEG = "VEG", "Vegetarian"
    NON_VEG = "NON_VEG", "Non-Vegetarian"
    EGG = "EGG", "Contains Egg"


class MenuCategory(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    canteen = models.ForeignKey(
        "canteens.Canteen",
        on_delete=models.CASCADE,
        related_name="categories",
    )
    name = models.CharField(max_length=120)
    display_order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "menu_category"
        unique_together = ("canteen", "name")
        ordering = ["display_order", "name"]
        verbose_name_plural = "Menu categories"

    def __str__(self) -> str:
        return f"{self.name} ({self.canteen_id})"


class MenuItem(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    canteen = models.ForeignKey(
        "canteens.Canteen",
        on_delete=models.CASCADE,
        related_name="menu_items",
    )
    category = models.ForeignKey(
        MenuCategory,
        on_delete=models.CASCADE,
        related_name="items",
    )
    name = models.CharField(max_length=150)
    description = models.TextField(blank=True, default="")
    price = models.DecimalField(max_digits=8, decimal_places=2)
    food_type = models.CharField(
        max_length=20,
        choices=FoodType.choices,
        default=FoodType.VEG,
    )
    prep_time_minutes = models.PositiveIntegerField(default=10)
    image_url = models.URLField(blank=True, default="")
    is_available = models.BooleanField(default=True)
    daily_stock_limit = models.PositiveIntegerField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "menu_item"
        unique_together = ("canteen", "name")
        ordering = ["name"]
        indexes = [
            models.Index(fields=["canteen", "is_active", "is_available"]),
            models.Index(fields=["category", "is_active"]),
        ]

    def __str__(self) -> str:
        return f"{self.name} - {self.price}"


class ItemOptionGroup(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    item = models.ForeignKey(
        MenuItem,
        on_delete=models.CASCADE,
        related_name="option_groups",
    )
    name = models.CharField(max_length=100)
    is_required = models.BooleanField(default=False)
    max_selections = models.PositiveIntegerField(default=1)

    class Meta:
        db_table = "menu_item_option_group"
        ordering = ["name"]

    def __str__(self) -> str:
        return f"{self.name} ({self.item.name})"


class ItemOptionChoice(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    group = models.ForeignKey(
        ItemOptionGroup,
        on_delete=models.CASCADE,
        related_name="choices",
    )
    label = models.CharField(max_length=100)
    extra_price = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        default=Decimal("0.00"),
    )
    is_available = models.BooleanField(default=True)

    class Meta:
        db_table = "menu_item_option_choice"
        ordering = ["label"]

    def __str__(self) -> str:
        return f"{self.label} (+{self.extra_price})"
