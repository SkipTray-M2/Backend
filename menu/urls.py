from django.urls import path

from menu.views import (
    CanteenCatalogView,
    CategoryAvailabilityBulkView,
    ItemAvailabilityToggleView,
    MenuCategoryCreateView,
    MenuCategoryUpdateView,
    MenuItemCreateView,
    MenuItemOptionGroupCreateView,
    MenuItemUpdateView,
)

app_name = "menu"

urlpatterns = [
    path(
        "canteen/<uuid:canteen_id>/catalog/",
        CanteenCatalogView.as_view(),
        name="canteen-catalog",
    ),
    path(
        "canteen/<uuid:canteen_id>/categories/",
        MenuCategoryCreateView.as_view(),
        name="category-create",
    ),
    path(
        "categories/<uuid:category_id>/",
        MenuCategoryUpdateView.as_view(),
        name="category-update",
    ),
    path(
        "canteen/<uuid:canteen_id>/items/",
        MenuItemCreateView.as_view(),
        name="item-create",
    ),
    path(
        "items/<uuid:item_id>/",
        MenuItemUpdateView.as_view(),
        name="item-update",
    ),
    path(
        "items/<uuid:item_id>/availability/",
        ItemAvailabilityToggleView.as_view(),
        name="item-availability",
    ),
    path(
        "categories/<uuid:category_id>/availability/",
        CategoryAvailabilityBulkView.as_view(),
        name="category-availability",
    ),
    path(
        "items/<uuid:item_id>/options/",
        MenuItemOptionGroupCreateView.as_view(),
        name="item-options-create",
    ),
]
