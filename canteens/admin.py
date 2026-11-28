from django.contrib import admin
from canteens.models import Canteen


@admin.register(Canteen)
class CanteenAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "tenant",
        "location_block",
        "is_open",
        "is_active",
        "opening_time",
        "closing_time",
        "prep_buffer_minutes",
    )
    list_filter = ("tenant", "is_open", "is_active")
    search_fields = ("name", "location_block", "tenant__name", "tenant__slug")
