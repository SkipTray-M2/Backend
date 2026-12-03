import re
import uuid
from zoneinfo import available_timezones

from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import URLValidator
from django.db import models

from config.exceptions import InvalidColorFormatException

HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
VALID_TIMEZONES = available_timezones()


class Tenant(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=150)
    slug = models.SlugField(max_length=80, unique=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "tenants_tenant"
        ordering = ["name"]

    def __str__(self) -> str:
        return f"{self.name} ({self.slug})"


class TenantSettings(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.OneToOneField(
        Tenant,
        on_delete=models.CASCADE,
        related_name="settings",
    )
    display_name = models.CharField(max_length=120)
    logo_url = models.URLField(blank=True, default="")
    primary_color = models.CharField(max_length=7, default="#1B365D")
    timezone = models.CharField(max_length=64, default="Asia/Kolkata")

    class Meta:
        db_table = "tenants_tenant_settings"
        verbose_name_plural = "Tenant settings"

    def clean(self) -> None:
        if not self.display_name or len(self.display_name.strip()) > 120:
            raise DjangoValidationError({"display_name": "Display name must be 1 to 120 characters."})
        if self.logo_url:
            URLValidator()(self.logo_url)
        if not HEX_COLOR_RE.match((self.primary_color or "").strip()):
            raise InvalidColorFormatException(
                "primary_color must match ^#[0-9A-Fa-f]{6}$."
            )
        tz = (self.timezone or "Asia/Kolkata").strip()
        if tz not in VALID_TIMEZONES:
            raise DjangoValidationError({"timezone": f"Invalid IANA timezone: '{tz}'."})

    def __str__(self) -> str:
        return f"Settings for {self.tenant.slug}"