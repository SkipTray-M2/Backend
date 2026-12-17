"""DRF input serializers for PRD 5B, PRD 1B, and PRD 3B endpoints."""

from __future__ import annotations

from rest_framework import serializers

from domain.canteens.entities import SHORT_DESCRIPTION_MAX_LENGTH


class StrictOptionalCharField(serializers.CharField):
    """CharField that rejects non-string values rather than coercing scalars."""

    def to_internal_value(self, data):
        if not isinstance(data, str):
            self.fail("invalid")
        return super().to_internal_value(data)


class StrictPositiveIntField(serializers.IntegerField):
    """IntegerField that rejects booleans and floats."""

    def to_internal_value(self, data):
        if isinstance(data, (bool, float)):
            self.fail("invalid")
        return super().to_internal_value(data)


# --- PRD 5B ---


class CreateTenantSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=150, required=False, allow_blank=True, default="")
    slug = serializers.CharField(max_length=40, required=False, allow_null=True, default=None)
    display_name = serializers.CharField(max_length=150)
    logo_url = serializers.CharField(required=False, allow_blank=True, default="")
    primary_color = serializers.CharField(required=False, default="#1B365D")
    timezone = serializers.CharField(required=False, default="Asia/Kolkata")

    def validate(self, attrs: dict) -> dict:
        if not (attrs.get("name") or "").strip():
            attrs["name"] = (attrs.get("display_name") or "").strip()
        if not attrs["name"]:
            raise serializers.ValidationError({"name": ["Tenant name or display_name is required."]})
        return attrs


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


def _resolve_slug_alias(attrs: dict, *, required: bool) -> str | None:
    has_slug = "slug" in attrs
    has_code = "code" in attrs
    raw_slug = attrs.pop("slug", None)
    raw_code = attrs.pop("code", None)
    if has_slug and has_code:
        if (raw_slug or "").strip().lower() != (raw_code or "").strip().lower():
            raise serializers.ValidationError({"slug": ["Conflicting 'slug' and 'code' values provided."]})
    resolved = raw_slug if has_slug else raw_code
    if required and resolved is None:
        raise serializers.ValidationError({"slug": ["This field is required."]})
    return resolved


class SuperAdminCreateTenantSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=150, required=False, allow_blank=True, default="")
    slug = serializers.CharField(max_length=40, required=False, allow_null=True)
    code = serializers.CharField(max_length=40, required=False, allow_null=True)
    display_name = serializers.CharField(max_length=150, required=False, allow_blank=True, default="")
    logo_url = serializers.CharField(required=False, allow_blank=True, default="")
    primary_color = serializers.CharField(required=False, default="#1B365D")
    timezone = serializers.CharField(required=False, default="Asia/Kolkata")

    def validate(self, attrs: dict) -> dict:
        attrs["slug"] = _resolve_slug_alias(attrs, required=False)
        cleaned_name = (attrs.get("name") or "").strip()
        cleaned_display = (attrs.get("display_name") or "").strip()
        if not cleaned_display:
            cleaned_display = cleaned_name
        if not cleaned_name:
            cleaned_name = cleaned_display
        if not cleaned_name:
            raise serializers.ValidationError({"name": ["Tenant name or display_name is required."]})
        attrs["name"] = cleaned_name
        attrs["display_name"] = cleaned_display
        return attrs


class _PartialTenantSettingsSerializer(serializers.Serializer):
    display_name = serializers.CharField(max_length=150, required=False)
    logo_url = serializers.CharField(required=False, allow_blank=True, allow_null=True)
    primary_color = serializers.CharField(required=False)
    timezone = serializers.CharField(required=False)


class SuperAdminUpdateTenantSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=150, required=False)
    slug = serializers.CharField(max_length=40, required=False)
    code = serializers.CharField(max_length=40, required=False)
    is_active = serializers.BooleanField(required=False)
    display_name = serializers.CharField(max_length=150, required=False)
    logo_url = serializers.CharField(required=False, allow_blank=True, allow_null=True)
    primary_color = serializers.CharField(required=False)
    timezone = serializers.CharField(required=False)
    settings = _PartialTenantSettingsSerializer(required=False)

    def validate(self, attrs: dict) -> dict:
        resolved_slug = _resolve_slug_alias(attrs, required=False)
        if resolved_slug is not None:
            attrs["slug"] = resolved_slug
        nested_settings = attrs.pop("settings", None)
        if isinstance(nested_settings, dict):
            for key in ("display_name", "logo_url", "primary_color", "timezone"):
                if key in nested_settings and key not in attrs:
                    attrs[key] = nested_settings[key]
        if "logo_url" in attrs and attrs["logo_url"] is None:
            attrs["logo_url"] = ""
        return attrs


class SuperAdminProvisionUniAdminSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=150)
    email = serializers.EmailField(max_length=254)
    password = serializers.CharField(
        min_length=8,
        write_only=True,
        required=False,
        allow_null=True,
        default=None,
    )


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
    short_description = StrictOptionalCharField(
        max_length=SHORT_DESCRIPTION_MAX_LENGTH,
        required=False,
        allow_null=True,
        allow_blank=True,
    )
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
    max_items_per_order = StrictPositiveIntField(min_value=1, required=False)


class CanteenTaxConfigSerializer(serializers.Serializer):
    gst_rate_percent = serializers.DecimalField(max_digits=5, decimal_places=2)
    is_tax_inclusive = serializers.BooleanField(default=True)
    gstin = serializers.CharField(max_length=15, required=False, allow_null=True, allow_blank=True, default=None)


class ProvisionStaffSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=150)
    email = serializers.EmailField(max_length=254)
    password = serializers.CharField(
        min_length=8,
        write_only=True,
        required=False,
        allow_blank=True,
        allow_null=True,
        default=None,
    )
    id_number = serializers.CharField(max_length=64, required=False, allow_null=True, allow_blank=True, default=None)


class ReviewReplySerializer(serializers.Serializer):
    admin_reply = serializers.CharField(max_length=500)
