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
