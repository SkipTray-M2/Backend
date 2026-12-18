"""Unmanaged Django ORM models mapped strictly to Supabase v2 public.* schema."""

from __future__ import annotations

from decimal import Decimal
import uuid

from django.db import models


class PublicTenant(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    name = models.CharField(max_length=150)
    slug = models.CharField(max_length=40, unique=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        managed = False
        db_table = "tenants"


class PublicTenantSettings(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    tenant = models.OneToOneField(
        PublicTenant,
        on_delete=models.CASCADE,
        db_column="tenant_id",
        related_name="v2_settings",
    )
    display_name = models.CharField(max_length=150)
    logo_url = models.TextField(blank=True, default="")
    primary_color = models.CharField(max_length=7, default="#1B365D")
    timezone = models.CharField(max_length=64, default="Asia/Kolkata")

    class Meta:
        managed = False
        db_table = "tenant_settings"


class PublicProfile(models.Model):
    id = models.UUIDField(primary_key=True)
    name = models.CharField(max_length=150)
    id_number = models.CharField(max_length=64, null=True, blank=True)
    department = models.CharField(max_length=120, null=True, blank=True)
    phone_number = models.CharField(max_length=32, null=True, blank=True)
    role = models.CharField(max_length=32, default="STUDENT")
    strike_count = models.IntegerField(default=0)
    suspended_until = models.DateTimeField(null=True, blank=True)
    tenant_id = models.UUIDField(null=True, blank=True)
    canteen_id = models.UUIDField(null=True, blank=True)
    avatar_url = models.TextField(null=True, blank=True)
    must_change_password = models.BooleanField(default=False)
    guest_expires_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        managed = False
        db_table = "profiles"


class PublicCanteen(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    tenant_id = models.UUIDField()
    name = models.CharField(max_length=150)
    code = models.CharField(max_length=32, null=True, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        managed = False
        db_table = "canteens"


class PublicLunchSlotConfig(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    canteen_id = models.UUIDField(unique=True)
    tenant_id = models.UUIDField(null=True, blank=True)
    service_start_time = models.CharField(max_length=8, default="12:00")
    service_end_time = models.CharField(max_length=8, default="14:00")
    slot_duration_minutes = models.IntegerField(default=15)
    min_notice_minutes = models.IntegerField(default=30)
    is_lunch_enabled = models.BooleanField(default=True)
    is_sunday_closed = models.BooleanField(default=True)
    disabled_slots = models.JSONField(default=list)
    slot_capacities = models.JSONField(default=dict)
    custom_slots = models.JSONField(default=list)
    default_slot_capacity = models.IntegerField(default=20)
    default_prep_time_minutes = models.IntegerField(default=10)
    max_concurrent_orders = models.IntegerField(default=15)
    order_cutoff_minutes = models.IntegerField(default=15)
    kitchen_parallelism = models.IntegerField(default=3)
    max_items_per_order = models.IntegerField(default=5)
    slot_mode = models.CharField(max_length=16, default="FIXED")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        managed = False
        db_table = "lunch_slot_configs"


class PublicCanteenTaxConfig(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    tenant_id = models.UUIDField()
    canteen_id = models.UUIDField(unique=True)
    gst_rate_percent = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("5.00"))
    is_tax_inclusive = models.BooleanField(default=True)
    gstin = models.CharField(max_length=20, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        managed = False
        db_table = "canteen_tax_configs"


class PublicInvProduct(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    tenant_id = models.UUIDField()
    canteen_id = models.UUIDField(null=True, blank=True)
    product_name = models.TextField()
    category = models.TextField(null=True, blank=True)
    product_type = models.CharField(max_length=24, default="PREPARED")
    sku = models.TextField(null=True, blank=True)
    purchase_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    selling_price = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0.00"))
    current_stock = models.IntegerField(default=0)
    min_stock = models.IntegerField(default=0)
    expiry_date = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        managed = False
        db_table = "inv_products"


class PublicInvTransaction(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    tenant_id = models.UUIDField()
    canteen_id = models.UUIDField(null=True, blank=True)
    product_id = models.UUIDField()
    transaction_type = models.CharField(max_length=24)
    quantity = models.IntegerField()
    reference_id = models.UUIDField(null=True, blank=True)
    notes = models.TextField(null=True, blank=True)
    created_by = models.UUIDField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        managed = False
        db_table = "inv_transactions"


class PublicInvDailyFood(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    tenant_id = models.UUIDField()
    canteen_id = models.UUIDField(null=True, blank=True)
    product_id = models.UUIDField()
    record_date = models.DateField()
    opening_quantity = models.IntegerField(default=0)
    sold_quantity = models.IntegerField(default=0)
    wasted_quantity = models.IntegerField(default=0)
    created_by = models.UUIDField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        managed = False
        db_table = "inv_daily_food"


class PublicMenuItem(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    tenant_id = models.UUIDField()
    canteen_id = models.UUIDField()
    name = models.CharField(max_length=100)
    short_description = models.CharField(max_length=200, null=True, blank=True)
    veg_non_veg = models.CharField(max_length=16, default="VEG")
    is_sold_out = models.BooleanField(default=False)
    price = models.DecimalField(max_digits=10, decimal_places=2)
    prep_time_minutes = models.IntegerField(default=10)
    category = models.CharField(max_length=64, default="Meals")
    gst_rate_percent = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    hsn_code = models.CharField(max_length=16, null=True, blank=True, default="996331")
    is_special = models.BooleanField(default=False)
    special_tag = models.CharField(max_length=32, null=True, blank=True)
    special_expires_at = models.DateTimeField(null=True, blank=True)
    inv_product_id = models.UUIDField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        managed = False
        db_table = "menu_items"


class PublicPayment(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    tenant_id = models.UUIDField(null=True, blank=True)
    user_id = models.UUIDField()
    provider_order_id = models.TextField()
    provider_payment_id = models.TextField(null=True, blank=True, unique=True)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    status = models.CharField(max_length=24, default="PENDING")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        managed = False
        db_table = "payments"


class PublicOrder(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    tenant_id = models.UUIDField()
    canteen_id = models.UUIDField()
    user_id = models.UUIDField()
    payment_id = models.UUIDField(null=True, blank=True)
    payment_intent_id = models.UUIDField(null=True, blank=True)
    payment_status = models.CharField(max_length=32, default="PENDING")
    status = models.CharField(max_length=32, default="PLACED")
    order_number = models.IntegerField(default=1)
    pickup_time = models.CharField(max_length=32, default="12:00")
    requested_pickup_time = models.DateTimeField(null=True, blank=True)
    estimated_prep_duration_minutes = models.IntegerField(default=12)
    planned_prep_start_time = models.DateTimeField(null=True, blank=True)
    target_ready_by_time = models.DateTimeField(null=True, blank=True)
    preparation_started_at = models.DateTimeField(null=True, blank=True)
    accepted_at = models.DateTimeField(null=True, blank=True)
    ready_at = models.DateTimeField(null=True, blank=True)
    collected_at = models.DateTimeField(null=True, blank=True)
    otp_used_at = models.DateTimeField(null=True, blank=True)
    idempotency_key = models.UUIDField(null=True, blank=True, unique=True)
    is_takeaway = models.BooleanField(default=False)
    is_test = models.BooleanField(default=False)
    total_tax_amount = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    cancellation_reason = models.TextField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        managed = False
        db_table = "orders"


class PublicCanteenOrder(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    tenant_id = models.UUIDField()
    canteen_id = models.UUIDField()
    user_id = models.UUIDField()
    status = models.CharField(max_length=32)
    target_ready_by_time = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField()

    class Meta:
        managed = False
        db_table = "orders"


class PublicOrderItem(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    order_id = models.UUIDField()
    menu_item_id = models.UUIDField()
    quantity = models.IntegerField()
    unit_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)

    class Meta:
        managed = False
        db_table = "order_items"


class PublicOrderOtpChallenge(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    order_id = models.UUIDField()
    user_id = models.UUIDField()
    tenant_id = models.UUIDField()
    canteen_id = models.UUIDField()
    otp_hash = models.TextField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    attempts = models.IntegerField(default=0)
    max_attempts = models.IntegerField(default=5)
    resend_available_at = models.DateTimeField()
    status = models.CharField(max_length=24, default="ACTIVE")
    verified_at = models.DateTimeField(null=True, blank=True)
    verified_by = models.UUIDField(null=True, blank=True)

    class Meta:
        managed = False
        db_table = "order_otp_challenges"


class PublicItemReview(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    tenant_id = models.UUIDField()
    order_id = models.UUIDField()
    menu_item_id = models.UUIDField()
    user_id = models.UUIDField()
    rating = models.IntegerField()
    feedback_text = models.TextField(blank=True, default="")
    admin_reply = models.TextField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        managed = False
        db_table = "item_reviews"


class PublicUserFavorite(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    tenant_id = models.UUIDField()
    user_id = models.UUIDField()
    canteen_id = models.UUIDField()
    favorite_type = models.CharField(max_length=16)
    menu_item_id = models.UUIDField(null=True, blank=True)
    preset_name = models.CharField(max_length=80, null=True, blank=True)
    preset_items = models.JSONField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        managed = False
        db_table = "user_favorites"


class PublicUserDevice(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    tenant_id = models.UUIDField()
    user_id = models.UUIDField()
    push_token = models.TextField(unique=True)
    platform = models.CharField(max_length=16)
    is_active = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        managed = False
        db_table = "user_devices"


class PublicAdminProvisioningAuditLog(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    tenant_id = models.UUIDField()
    actor_id = models.UUIDField(null=True, blank=True)
    target_user_id = models.UUIDField(null=True, blank=True)
    canteen_id = models.UUIDField(null=True, blank=True)
    action = models.CharField(max_length=64)
    target_role = models.CharField(max_length=32, null=True, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    metadata = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        managed = False
        db_table = "admin_provisioning_audit_log"


class PublicOrderSecurityAuditLog(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    tenant_id = models.UUIDField()
    canteen_id = models.UUIDField()
    order_id = models.UUIDField()
    actor_id = models.UUIDField()
    action_type = models.CharField(max_length=64)
    attempt_count = models.IntegerField(default=0)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    metadata = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        managed = False
        db_table = "order_security_audit_log"


class PublicQuickMenuItem(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    tenant_id = models.UUIDField()
    canteen_id = models.UUIDField()
    name = models.CharField(max_length=100)
    is_special = models.BooleanField(default=False)
    special_tag = models.CharField(max_length=32, null=True, blank=True)
    special_expires_at = models.DateTimeField(null=True, blank=True)
    is_sold_out = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        managed = False
        db_table = "menu_items"


class PublicHandoverOrder(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    tenant_id = models.UUIDField()
    canteen_id = models.UUIDField()
    user_id = models.UUIDField()
    status = models.CharField(max_length=32)
    collected_at = models.DateTimeField(null=True, blank=True)
    otp_used_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField()

    class Meta:
        managed = False
        db_table = "orders"


class PublicOrderCollectionOverride(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    order_id = models.UUIDField()
    tenant_id = models.UUIDField()
    canteen_id = models.UUIDField()
    overridden_by = models.UUIDField()
    reason = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        managed = False
        db_table = "order_collection_overrides"


class PublicReview(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    tenant_id = models.UUIDField()
    canteen_id = models.UUIDField()
    order_id = models.UUIDField()
    reviewer_id = models.UUIDField()
    rating = models.PositiveSmallIntegerField()
    comment = models.TextField(blank=True, default="")
    admin_reply = models.TextField(null=True, blank=True)
    replied_by = models.UUIDField(null=True, blank=True)
    replied_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        managed = False
        db_table = "reviews"


class PublicStrikeAudit(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    tenant_id = models.UUIDField()
    actor_id = models.UUIDField()
    student_id = models.UUIDField()
    order_id = models.UUIDField(null=True, blank=True)
    action = models.CharField(max_length=64)
    strikes_before = models.IntegerField(null=True, blank=True)
    strikes_after = models.IntegerField(null=True, blank=True)
    suspended_until_after = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        managed = False
        db_table = "strike_audit"


class PublicUserNotification(models.Model):
    id = models.CharField(primary_key=True, max_length=64)
    user_id = models.UUIDField()
    order_id = models.UUIDField(null=True, blank=True)
    order_number = models.IntegerField(null=True, blank=True)
    status = models.CharField(max_length=48)
    title = models.CharField(max_length=150)
    message = models.TextField()
    read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        managed = False
        db_table = "user_notifications"


class PublicOrderDelayLog(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    tenant_id = models.UUIDField()
    canteen_id = models.UUIDField()
    slot_label = models.TextField()
    delay_minutes = models.IntegerField()
    reason = models.TextField()
    affected_orders_count = models.IntegerField(default=0)
    broadcast_by = models.UUIDField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        managed = False
        db_table = "order_delay_logs"


class PublicAuthOrphanAuditLog(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    auth_user_id = models.UUIDField()
    tenant_id = models.UUIDField()
    operation = models.CharField(max_length=64, default="TENANT_DELETE_AUTH_CLEANUP")
    status = models.CharField(max_length=24, default="FAILED")
    failure_reason = models.TextField(default="", blank=True)
    attempt_count = models.IntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    last_attempted_at = models.DateTimeField(auto_now=True)
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        managed = False
        db_table = "auth_orphan_audit_log"
