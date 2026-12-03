"""Unmanaged Django ORM models mapped strictly to Supabase v2 public.* schema."""

from __future__ import annotations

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
    role = models.CharField(max_length=32, default="STUDENT")
    strike_count = models.IntegerField(default=0)
    suspended_until = models.DateTimeField(null=True, blank=True)
    tenant_id = models.UUIDField(null=True, blank=True)
    canteen_id = models.UUIDField(null=True, blank=True)
    avatar_url = models.TextField(null=True, blank=True)
    must_change_password = models.BooleanField(default=False)

    class Meta:
        managed = False
        db_table = "profiles"


class PublicCanteen(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    tenant_id = models.UUIDField()
    name = models.CharField(max_length=150)
    is_active = models.BooleanField(default=True)

    class Meta:
        managed = False
        db_table = "canteens"


class PublicOrder(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    tenant_id = models.UUIDField()
    canteen_id = models.UUIDField()
    user_id = models.UUIDField()
    status = models.CharField(max_length=32)
    created_at = models.DateTimeField()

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


class PublicAdminProvisioningAuditLog(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    tenant_id = models.UUIDField()
    actor_id = models.UUIDField()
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


class PublicInvProduct(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    tenant_id = models.UUIDField()
    canteen_id = models.UUIDField()
    name = models.CharField(max_length=120)
    unit = models.CharField(max_length=32, default="pcs")
    current_stock = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    reorder_level = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        managed = False
        db_table = "inv_products"


class PublicInvTransaction(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    tenant_id = models.UUIDField()
    canteen_id = models.UUIDField()
    product_id = models.UUIDField()
    actor_id = models.UUIDField()
    movement_type = models.CharField(max_length=32)
    quantity_delta = models.DecimalField(max_digits=10, decimal_places=2)
    resulting_stock = models.DecimalField(max_digits=10, decimal_places=2)
    reason = models.CharField(max_length=255, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        managed = False
        db_table = "inv_transactions"


class PublicInvDailyFood(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    tenant_id = models.UUIDField()
    canteen_id = models.UUIDField()
    item_id = models.UUIDField()
    record_date = models.DateField()
    prepared_qty = models.PositiveIntegerField(default=0)
    leftover_qty = models.PositiveIntegerField(default=0)
    notes = models.CharField(max_length=255, blank=True, default="")
    updated_by = models.UUIDField()
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        managed = False
        db_table = "inv_daily_food"


class PublicMenuItem(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    tenant_id = models.UUIDField()
    canteen_id = models.UUIDField()
    name = models.CharField(max_length=100)
    description = models.TextField(blank=True, default="")
    price = models.DecimalField(max_digits=10, decimal_places=2)
    veg_non_veg = models.CharField(max_length=16, default="VEG")
    category = models.CharField(max_length=80)
    prep_time_minutes = models.PositiveIntegerField(default=10)
    gst_rate_percent = models.DecimalField(max_digits=5, decimal_places=2, default=5)
    hsn_code = models.CharField(max_length=16, default="996331")
    inv_product_id = models.UUIDField(null=True, blank=True)
    is_sold_out = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        managed = False
        db_table = "menu_items"


class PublicLunchSlotConfig(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    tenant_id = models.UUIDField()
    canteen_id = models.UUIDField(unique=True)
    slot_mode = models.CharField(max_length=16, default="FIXED")
    timezone = models.CharField(max_length=64, default="Asia/Kolkata")
    slots = models.JSONField(default=list)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        managed = False
        db_table = "lunch_slot_configs"


class PublicCanteenTaxConfig(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    tenant_id = models.UUIDField()
    canteen_id = models.UUIDField(unique=True)
    gst_rate_percent = models.DecimalField(max_digits=5, decimal_places=2, default=5)
    gstin = models.CharField(max_length=20, blank=True, default="")
    is_tax_inclusive = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        managed = False
        db_table = "canteen_tax_configs"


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
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    tenant_id = models.UUIDField()
    user_id = models.UUIDField()
    order_id = models.UUIDField(null=True, blank=True)
    notification_type = models.CharField(max_length=64)
    title = models.CharField(max_length=150)
    body = models.TextField()
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        managed = False
        db_table = "user_notifications"
