from django.contrib import admin

from menu.models import ItemOptionChoice, ItemOptionGroup, MenuCategory, MenuItem


@admin.register(MenuCategory)
class MenuCategoryAdmin(admin.ModelAdmin):
    list_display = ("name", "canteen", "display_order", "is_active", "created_at")
    list_filter = ("is_active",)
    search_fields = ("name",)


@admin.register(MenuItem)
class MenuItemAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "canteen",
        "category",
        "price",
        "food_type",
        "is_available",
        "daily_stock_limit",
        "is_active",
    )
    list_filter = ("food_type", "is_available", "is_active")
    search_fields = ("name", "description")


@admin.register(ItemOptionGroup)
class ItemOptionGroupAdmin(admin.ModelAdmin):
    list_display = ("name", "item", "is_required", "max_selections")
    list_filter = ("is_required",)
    search_fields = ("name",)


@admin.register(ItemOptionChoice)
class ItemOptionChoiceAdmin(admin.ModelAdmin):
    list_display = ("label", "group", "extra_price", "is_available")
    list_filter = ("is_available",)
    search_fields = ("label",)
