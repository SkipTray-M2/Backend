"""DRF input serializers for PRD 5B, PRD 1B, and PRD 3B endpoints."""

from __future__ import annotations

from rest_framework import serializers


# --- PRD 5B ---


class CreateTenantSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=150)
    slug = serializers.CharField(max_length=40)
    display_name = serializers.CharField(max_length=150)
    logo_url = serializers.CharField(required=False, allow_blank=True, default="")
    primary_color = serializers.CharField(required=False, default="#1B365D")
    timezone = serializers.CharField(required=False, default="Asia/Kolkata")


class UpdateTenantSettingsSerializer(serializers.Serializer):
    display_name = serializers.CharField(max_length=150)
    logo_url = serializers.CharField(required=False, allow_blank=True, default="")
    primary_color = serializers.CharField(required=False, default="#1B365D")
    timezone = serializers.CharField(required=False, default="Asia/Kolkata")


class ToggleTenantStatusSerializer(serializers.Serializer):
    is_active = serializers.BooleanField()


class ProvisionUniAdminSerializer(serializers.Serializer):
    tenant_id = serializers.UUIDField()
    name = serializers.CharField(max_length=150)
    email = serializers.EmailField(max_length=254)
    password = serializers.CharField(min_length=8, write_only=True)


# --- PRD 1B (Consumer) ---


class PresetItemSerializer(serializers.Serializer):
    menu_item_id = serializers.UUIDField()
    quantity = serializers.IntegerField(min_value=1, default=1)


class CreateFavoriteSerializer(serializers.Serializer):
    favorite_type = serializers.ChoiceField(choices=["ITEM", "PRESET"])
    canteen_id = serializers.UUIDField()
    menu_item_id = serializers.UUIDField(required=False, allow_null=True, default=None)
    preset_name = serializers.CharField(max_length=80, required=False, allow_null=True, allow_blank=True, default=None)
    preset_items = PresetItemSerializer(many=True, required=False, default=list)


class PlaceOrderItemSerializer(serializers.Serializer):
    menu_item_id = serializers.UUIDField()
    quantity = serializers.IntegerField(min_value=1)


class PlaceOrderSerializer(serializers.Serializer):
    canteen_id = serializers.UUIDField()
    pickup_time = serializers.CharField(max_length=32)
    requested_pickup_time = serializers.CharField(max_length=32, required=False, allow_blank=True, default="")
    is_takeaway = serializers.BooleanField(default=False)
    idempotency_key = serializers.CharField(max_length=128)
    items = PlaceOrderItemSerializer(many=True, allow_empty=False)


class ReorderPreviewSerializer(serializers.Serializer):
    source_type = serializers.ChoiceField(choices=["ORDER", "PRESET"])
    source_id = serializers.UUIDField()


class ReorderExecuteSerializer(serializers.Serializer):
    source_type = serializers.ChoiceField(choices=["ORDER", "PRESET"])
    source_id = serializers.UUIDField()
    pickup_time = serializers.CharField(max_length=32, required=False, allow_null=True, allow_blank=True, default=None)
    is_takeaway = serializers.BooleanField(default=False)
    exclude_item_ids = serializers.ListField(
        child=serializers.UUIDField(),
        required=False,
        default=list,
    )
    idempotency_key = serializers.CharField(max_length=128)


class CancelOrderSerializer(serializers.Serializer):
    cancellation_reason = serializers.CharField(required=False, allow_blank=True, allow_null=True, default=None)


class SingleItemReviewSerializer(serializers.Serializer):
    menu_item_id = serializers.UUIDField()
    rating = serializers.IntegerField(min_value=1, max_value=5)
    feedback_text = serializers.CharField(max_length=1000, required=False, allow_blank=True, default="")


class SubmitReviewsSerializer(serializers.Serializer):
    order_id = serializers.UUIDField()
    reviews = SingleItemReviewSerializer(many=True, allow_empty=False)


class RegisterDeviceSerializer(serializers.Serializer):
    push_token = serializers.CharField(max_length=512)
    platform = serializers.ChoiceField(choices=["IOS", "ANDROID"])


# --- PRD 3B (Canteen Admin) ---


class MenuItemSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=100)
    description = serializers.CharField(required=False, allow_blank=True, default="")
    price = serializers.DecimalField(max_digits=10, decimal_places=2)
    veg_non_veg = serializers.ChoiceField(choices=["VEG", "NON_VEG", "EGG"])
    category = serializers.CharField(max_length=64)
    prep_time_minutes = serializers.IntegerField(min_value=1, max_value=120, default=10)
    gst_rate_percent = serializers.DecimalField(
        max_digits=5, decimal_places=2, required=False, allow_null=True, default=None
    )
    hsn_code = serializers.CharField(max_length=16, required=False, allow_null=True, allow_blank=True, default=None)
    inv_product_id = serializers.UUIDField(required=False, allow_null=True, default=None)
    is_sold_out = serializers.BooleanField(required=False, default=False)
    is_available = serializers.BooleanField(required=False, default=True)


class InvProductSerializer(serializers.Serializer):
    product_name = serializers.CharField(max_length=120)
    product_type = serializers.ChoiceField(
        choices=["PACKAGED", "PREPARED", "RAW_MATERIAL", "BEVERAGE"],
        required=False,
        default="PREPARED",
    )
    selling_price = serializers.DecimalField(max_digits=10, decimal_places=2, required=False, default="0.00")
    current_stock = serializers.IntegerField(min_value=0, required=False, default=0)
    min_stock = serializers.IntegerField(min_value=0, required=False, default=0)
    category = serializers.CharField(max_length=64, required=False, allow_null=True, allow_blank=True, default=None)
    sku = serializers.CharField(max_length=64, required=False, allow_null=True, allow_blank=True, default=None)
    purchase_price = serializers.DecimalField(
        max_digits=10, decimal_places=2, required=False, allow_null=True, default=None
    )


class StockMovementSerializer(serializers.Serializer):
    product_id = serializers.UUIDField()
    transaction_type = serializers.ChoiceField(
        choices=["IN", "OUT", "ADJUSTMENT", "WASTE", "STOCK_IN", "WASTAGE"]
    )
    quantity = serializers.IntegerField()
    notes = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")


class DailyFoodSerializer(serializers.Serializer):
    product_id = serializers.UUIDField()
    record_date = serializers.DateField()
    opening_quantity = serializers.IntegerField(min_value=0)
    wasted_quantity = serializers.IntegerField(min_value=0)
    sold_quantity = serializers.IntegerField(min_value=0, required=False, default=0)


class LunchSlotConfigSerializer(serializers.Serializer):
    is_lunch_enabled = serializers.BooleanField(default=True)
    is_sunday_closed = serializers.BooleanField(default=True)
    slot_mode = serializers.ChoiceField(choices=["FIXED", "CUSTOM"], default="FIXED")
    service_start_time = serializers.CharField(max_length=8, default="11:30")
    service_end_time = serializers.CharField(max_length=8, default="15:00")
    slot_duration_minutes = serializers.IntegerField(default=15)
    custom_slots = serializers.ListField(child=serializers.CharField(), required=False, default=list)
    disabled_slots = serializers.ListField(child=serializers.CharField(), required=False, default=list)
    slot_capacities = serializers.DictField(child=serializers.IntegerField(), required=False, default=dict)
    default_slot_capacity = serializers.IntegerField(min_value=1, default=20)
    max_concurrent_orders = serializers.IntegerField(min_value=1, default=30)
    min_notice_minutes = serializers.IntegerField(min_value=0, default=10)
    order_cutoff_minutes = serializers.IntegerField(min_value=0, default=5)
    kitchen_parallelism = serializers.IntegerField(min_value=1, default=3)


class CanteenTaxConfigSerializer(serializers.Serializer):
    gst_rate_percent = serializers.DecimalField(max_digits=5, decimal_places=2)
    is_tax_inclusive = serializers.BooleanField(default=True)
    gstin = serializers.CharField(max_length=15, required=False, allow_null=True, allow_blank=True, default=None)


class ProvisionStaffSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=150)
    email = serializers.EmailField(max_length=254)
    password = serializers.CharField(min_length=8, write_only=True)
    id_number = serializers.CharField(max_length=64, required=False, allow_null=True, allow_blank=True, default=None)


class ReviewReplySerializer(serializers.Serializer):
    admin_reply = serializers.CharField(max_length=500)
