import uuid
from django.db import models


class MenuItem(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    canteen = models.ForeignKey(
        "canteens.Canteen",
        on_delete=models.CASCADE,
        related_name="menu_items",
    )
    name = models.CharField(max_length=150)
    price = models.DecimalField(max_digits=8, decimal_places=2)
    prep_time_minutes = models.PositiveIntegerField(default=10)
    is_available = models.BooleanField(default=True)
    daily_stock_limit = models.PositiveIntegerField(null=True, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = "menu_menuitem"

    def __str__(self) -> str:
        return self.name


class ItemOptionGroup(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    menu_item = models.ForeignKey(
        MenuItem,
        on_delete=models.CASCADE,
        related_name="option_groups",
    )
    name = models.CharField(max_length=100)

    class Meta:
        db_table = "menu_itemoptiongroup"

    def __str__(self) -> str:
        return self.name


class ItemOptionChoice(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    group = models.ForeignKey(
        ItemOptionGroup,
        on_delete=models.CASCADE,
        related_name="choices",
    )
    label = models.CharField(max_length=100)
    extra_price = models.DecimalField(max_digits=6, decimal_places=2, default=0)
    is_available = models.BooleanField(default=True)

    class Meta:
        db_table = "menu_itemoptionchoice"

    def __str__(self) -> str:
        return self.label
