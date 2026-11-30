from decimal import Decimal

from rest_framework import serializers

from menu.models import (
    FoodType,
    ItemOptionChoice,
    ItemOptionGroup,
    MenuCategory,
    MenuItem,
)


class ItemOptionChoiceSerializer(serializers.ModelSerializer):
    class Meta:
        model = ItemOptionChoice
        fields = [
            "id",
            "label",
            "extra_price",
            "is_available",
        ]
        read_only_fields = ["id"]


class ItemOptionGroupSerializer(serializers.ModelSerializer):
    choices = ItemOptionChoiceSerializer(many=True, read_only=True)

    class Meta:
        model = ItemOptionGroup
        fields = [
            "id",
            "item",
            "name",
            "is_required",
            "max_selections",
            "choices",
        ]
        read_only_fields = ["id", "item", "choices"]


class CatalogItemOptionGroupSerializer(serializers.ModelSerializer):
    choices = ItemOptionChoiceSerializer(many=True, read_only=True)

    class Meta:
        model = ItemOptionGroup
        fields = [
            "id",
            "name",
            "is_required",
            "max_selections",
            "choices",
        ]


class MenuCategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = MenuCategory
        fields = [
            "id",
            "canteen",
            "name",
            "display_order",
            "is_active",
            "created_at",
        ]
        read_only_fields = ["id", "canteen", "created_at"]


class MenuItemSerializer(serializers.ModelSerializer):
    option_groups = CatalogItemOptionGroupSerializer(many=True, read_only=True)

    class Meta:
        model = MenuItem
        fields = [
            "id",
            "canteen",
            "category",
            "name",
            "description",
            "price",
            "food_type",
            "prep_time_minutes",
            "image_url",
            "is_available",
            "daily_stock_limit",
            "is_active",
            "option_groups",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "canteen", "option_groups", "created_at", "updated_at"]


class CatalogMenuItemSerializer(serializers.ModelSerializer):
    option_groups = CatalogItemOptionGroupSerializer(many=True, read_only=True)

    class Meta:
        model = MenuItem
        fields = [
            "id",
            "name",
            "description",
            "price",
            "food_type",
            "prep_time_minutes",
            "image_url",
            "is_available",
            "daily_stock_limit",
            "option_groups",
        ]


class CatalogCategorySerializer(serializers.ModelSerializer):
    items = serializers.SerializerMethodField()

    class Meta:
        model = MenuCategory
        fields = [
            "id",
            "name",
            "display_order",
            "items",
        ]

    def get_items(self, obj):
        items = getattr(obj, "filtered_items", None)
        if items is None:
            items = obj.items.filter(is_active=True)
        return CatalogMenuItemSerializer(items, many=True).data


class MenuCategoryCreateSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=120)
    display_order = serializers.IntegerField(required=False, default=0)


class MenuCategoryUpdateSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=120, required=False)
    display_order = serializers.IntegerField(required=False)
    is_active = serializers.BooleanField(required=False)


class MenuItemCreateSerializer(serializers.Serializer):
    category_id = serializers.UUIDField()
    name = serializers.CharField(max_length=150)
    price = serializers.DecimalField(max_digits=8, decimal_places=2)
    food_type = serializers.ChoiceField(
        choices=FoodType.choices,
        required=False,
        default=FoodType.VEG,
    )
    description = serializers.CharField(required=False, allow_blank=True, default="")
    prep_time_minutes = serializers.IntegerField(required=False, default=10)
    image_url = serializers.URLField(required=False, allow_blank=True, default="")
    daily_stock_limit = serializers.IntegerField(
        required=False,
        allow_null=True,
        default=None,
    )


class MenuItemUpdateSerializer(serializers.Serializer):
    category_id = serializers.UUIDField(required=False)
    name = serializers.CharField(max_length=150, required=False)
    description = serializers.CharField(required=False, allow_blank=True)
    price = serializers.DecimalField(max_digits=8, decimal_places=2, required=False)
    food_type = serializers.ChoiceField(choices=FoodType.choices, required=False)
    prep_time_minutes = serializers.IntegerField(required=False)
    image_url = serializers.URLField(required=False, allow_blank=True)
    is_available = serializers.BooleanField(required=False)
    daily_stock_limit = serializers.IntegerField(required=False, allow_null=True)
    is_active = serializers.BooleanField(required=False)


class ItemAvailabilitySerializer(serializers.Serializer):
    is_available = serializers.BooleanField()
    daily_stock_limit = serializers.IntegerField(
        required=False,
        allow_null=True,
        default=None,
    )


class CategoryAvailabilitySerializer(serializers.Serializer):
    is_available = serializers.BooleanField()


class ItemOptionChoiceInputSerializer(serializers.Serializer):
    label = serializers.CharField(max_length=100)
    extra_price = serializers.DecimalField(
        max_digits=6,
        decimal_places=2,
        required=False,
        default=Decimal("0.00"),
    )
    is_available = serializers.BooleanField(required=False, default=True)


class ItemOptionGroupCreateSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=100)
    is_required = serializers.BooleanField(required=False, default=False)
    max_selections = serializers.IntegerField(required=False, default=1)
    choices = ItemOptionChoiceInputSerializer(many=True, required=False, default=list)
