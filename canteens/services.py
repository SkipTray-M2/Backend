import re
from uuid import UUID
from django.core.validators import validate_slug
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone as dj_timezone
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from accounts.models import AdminProvisioningAuditLog, User, UserRole
from canteens.models import Canteen
from tenants.models import Tenant, TenantSettings

HEX_COLOR_PATTERN = re.compile(r"^#[0-9A-Fa-f]{6}$")
RESERVED_TENANT_SLUGS = {"system"}


def _ensure_active_actor(actor: User) -> None:
    if not actor or not actor.is_authenticated or not actor.is_active:
        raise PermissionDenied("Active user credentials are required.")
    if actor.suspended_until and actor.suspended_until > dj_timezone.now():
        raise PermissionDenied("Your account is currently suspended.")


def _require_active_request_tenant(request) -> Tenant:
    tenant = getattr(request, "tenant", None)
    if tenant is None or not tenant.is_active:
        raise ValidationError({"tenant": "An active tenant context is required."})
    return tenant


def _validate_operating_hours(opening_time, closing_time) -> None:
    if opening_time >= closing_time:
        raise ValidationError(
            {"closing_time": "Closing time must be after opening time."}
        )


def _validate_primary_color(primary_color: str) -> str:
    cleaned = (primary_color or "").strip()
    if not HEX_COLOR_PATTERN.match(cleaned):
        raise ValidationError(
            {"primary_color": "Primary color must be a valid 6-digit hex code (e.g. #1B365D)."}
        )
    return cleaned


def _authorize_canteen_manager(actor: User, canteen: Canteen) -> None:
    _ensure_active_actor(actor)
    if actor.tenant_id is None or str(actor.tenant_id) != str(canteen.tenant_id):
        raise PermissionDenied("You do not have access to canteens in this tenant.")
    if actor.role == UserRole.UNI_ADMIN:
        return
    if actor.role == UserRole.CANTEEN_ADMIN:
        if actor.canteen_id is not None and str(actor.canteen_id) == str(canteen.id):
            return
        raise PermissionDenied("CANTEEN_ADMIN can only manage their assigned canteen.")
    raise PermissionDenied("Only UNI_ADMIN or assigned CANTEEN_ADMIN can manage canteens.")


def _serialize_tenant_settings(tenant_settings: TenantSettings) -> dict:
    return {
        "id": str(tenant_settings.id),
        "tenant_id": str(tenant_settings.tenant_id),
        "tenant_name": tenant_settings.tenant.name,
        "tenant_slug": tenant_settings.tenant.slug,
        "display_name": tenant_settings.display_name,
        "logo_url": tenant_settings.logo_url,
        "primary_color": tenant_settings.primary_color,
        "timezone": tenant_settings.timezone,
    }


@transaction.atomic
def create_university_tenant(
    *,
    actor: User,
    name: str,
    slug: str,
    display_name: str,
    logo_url: str = "",
    primary_color: str = "#1B365D",
    timezone: str = "Asia/Kolkata",
) -> Tenant:
    _ensure_active_actor(actor)
    if actor.role != UserRole.SUPER_ADMIN:
        raise PermissionDenied("Only SUPER_ADMIN can onboard a new university tenant.")

    clean_name = (name or "").strip()
    if not clean_name:
        raise ValidationError({"name": "University name is required."})

    clean_display_name = (display_name or "").strip()
    if not clean_display_name:
        raise ValidationError({"display_name": "Display name is required."})

    normalized_slug = (slug or "").lower().strip()
    if not normalized_slug:
        raise ValidationError({"slug": "Tenant slug is required."})
    if normalized_slug in RESERVED_TENANT_SLUGS:
        raise ValidationError({"slug": f"The slug '{normalized_slug}' is reserved."})

    try:
        validate_slug(normalized_slug)
    except DjangoValidationError as exc:
        raise ValidationError({"slug": exc.messages[0]})

    if Tenant.objects.filter(slug=normalized_slug).exists():
        raise ValidationError({"slug": "A tenant with this slug already exists."})

    clean_color = _validate_primary_color(primary_color)
    clean_timezone = (timezone or "").strip() or "Asia/Kolkata"

    try:
        tenant = Tenant.objects.create(
            name=clean_name,
            slug=normalized_slug,
            is_active=True,
        )
        TenantSettings.objects.create(
            tenant=tenant,
            display_name=clean_display_name,
            logo_url=(logo_url or "").strip(),
            primary_color=clean_color,
            timezone=clean_timezone,
        )
    except IntegrityError:
        raise ValidationError({"slug": "A tenant with this slug already exists."})

    return Tenant.objects.select_related("settings").get(id=tenant.id)


@transaction.atomic
def update_tenant_branding(
    *,
    actor: User,
    tenant: Tenant | None,
    **branding_fields,
) -> dict:
    _ensure_active_actor(actor)
    if tenant is None:
        raise ValidationError({"tenant": "An active tenant context is required."})
    if not tenant.is_active:
        raise ValidationError({"tenant": "Cannot update branding for an inactive tenant."})

    if actor.role == UserRole.SUPER_ADMIN:
        pass
    elif actor.role == UserRole.UNI_ADMIN and str(actor.tenant_id) == str(tenant.id):
        pass
    else:
        raise PermissionDenied(
            "Only SUPER_ADMIN or a UNI_ADMIN belonging to this tenant can update branding."
        )

    settings_obj, _ = TenantSettings.objects.select_for_update().get_or_create(
        tenant=tenant,
        defaults={"display_name": tenant.name},
    )

    allowed_fields = {"display_name", "logo_url", "primary_color", "timezone"}
    updated_fields: list[str] = []

    if "display_name" in branding_fields:
        clean_display_name = (branding_fields["display_name"] or "").strip()
        if not clean_display_name:
            raise ValidationError({"display_name": "Display name cannot be blank."})
        settings_obj.display_name = clean_display_name
        updated_fields.append("display_name")

    if "logo_url" in branding_fields:
        settings_obj.logo_url = (branding_fields["logo_url"] or "").strip()
        updated_fields.append("logo_url")

    if "primary_color" in branding_fields:
        settings_obj.primary_color = _validate_primary_color(branding_fields["primary_color"])
        updated_fields.append("primary_color")

    if "timezone" in branding_fields:
        clean_tz = (branding_fields["timezone"] or "").strip()
        if not clean_tz:
            raise ValidationError({"timezone": "Timezone cannot be blank."})
        settings_obj.timezone = clean_tz
        updated_fields.append("timezone")

    unknown = set(branding_fields.keys()) - allowed_fields
    if unknown:
        raise ValidationError(
            {field: "This field cannot be updated via branding." for field in sorted(unknown)}
        )

    if updated_fields:
        settings_obj.save(update_fields=updated_fields)

    settings_obj.refresh_from_db()
    return _serialize_tenant_settings(settings_obj)


@transaction.atomic
def create_canteen(
    *,
    actor: User,
    request,
    name: str,
    location_block: str = "",
    opening_time,
    closing_time,
    prep_buffer_minutes: int = 10,
) -> Canteen:
    _ensure_active_actor(actor)
    tenant = _require_active_request_tenant(request)

    if actor.role != UserRole.UNI_ADMIN or str(actor.tenant_id) != str(tenant.id):
        raise PermissionDenied("Only a UNI_ADMIN of the active tenant can create canteens.")

    clean_name = (name or "").strip()
    if not clean_name:
        raise ValidationError({"name": "Canteen name is required."})

    _validate_operating_hours(opening_time, closing_time)
    if prep_buffer_minutes is None or prep_buffer_minutes < 0:
        raise ValidationError(
            {"prep_buffer_minutes": "Preparation buffer minutes must be 0 or greater."}
        )

    if Canteen.objects.filter(tenant=tenant, name__iexact=clean_name).exists():
        raise ValidationError({"name": "A canteen with this name already exists in this tenant."})

    try:
        return Canteen.objects.create(
            tenant=tenant,
            name=clean_name,
            location_block=(location_block or "").strip(),
            opening_time=opening_time,
            closing_time=closing_time,
            prep_buffer_minutes=prep_buffer_minutes,
        )
    except IntegrityError:
        raise ValidationError({"name": "A canteen with this name already exists in this tenant."})


@transaction.atomic
def update_canteen_details(
    *,
    actor: User,
    canteen_id: UUID,
    **updates,
) -> Canteen:
    _ensure_active_actor(actor)
    canteen = Canteen.objects.select_related("tenant").filter(id=canteen_id).first()
    if canteen is None:
        raise NotFound("Canteen not found.")

    _authorize_canteen_manager(actor, canteen)

    if "is_active" in updates and actor.role != UserRole.UNI_ADMIN:
        raise PermissionDenied("Only UNI_ADMIN can change canteen active status.")

    allowed_fields = {
        "name",
        "location_block",
        "opening_time",
        "closing_time",
        "prep_buffer_minutes",
        "is_open",
        "is_active",
    }
    unknown = set(updates.keys()) - allowed_fields
    if unknown:
        raise ValidationError(
            {field: "Unsupported canteen field." for field in sorted(unknown)}
        )

    new_opening = updates.get("opening_time", canteen.opening_time)
    new_closing = updates.get("closing_time", canteen.closing_time)
    _validate_operating_hours(new_opening, new_closing)

    if "prep_buffer_minutes" in updates:
        if updates["prep_buffer_minutes"] is None or updates["prep_buffer_minutes"] < 0:
            raise ValidationError(
                {"prep_buffer_minutes": "Preparation buffer minutes must be 0 or greater."}
            )

    if "name" in updates:
        clean_name = (updates["name"] or "").strip()
        if not clean_name:
            raise ValidationError({"name": "Canteen name cannot be blank."})
        duplicate = (
            Canteen.objects.filter(tenant=canteen.tenant, name__iexact=clean_name)
            .exclude(id=canteen.id)
            .exists()
        )
        if duplicate:
            raise ValidationError(
                {"name": "A canteen with this name already exists in this tenant."}
            )
        canteen.name = clean_name

    if "location_block" in updates:
        canteen.location_block = (updates["location_block"] or "").strip()
    if "opening_time" in updates:
        canteen.opening_time = updates["opening_time"]
    if "closing_time" in updates:
        canteen.closing_time = updates["closing_time"]
    if "prep_buffer_minutes" in updates:
        canteen.prep_buffer_minutes = updates["prep_buffer_minutes"]
    if "is_open" in updates:
        canteen.is_open = bool(updates["is_open"])
    if "is_active" in updates:
        canteen.is_active = bool(updates["is_active"])

    try:
        canteen.save()
    except IntegrityError:
        raise ValidationError({"name": "A canteen with this name already exists in this tenant."})
    return canteen


@transaction.atomic
def toggle_canteen_open_status(
    *,
    actor: User,
    canteen_id: UUID,
    is_open: bool,
) -> Canteen:
    _ensure_active_actor(actor)
    canteen = Canteen.objects.select_related("tenant").filter(id=canteen_id).first()
    if canteen is None:
        raise NotFound("Canteen not found.")

    _authorize_canteen_manager(actor, canteen)

    canteen.is_open = bool(is_open)
    canteen.save(update_fields=["is_open", "updated_at"])
    return canteen


def list_active_tenant_canteens(*, request):
    tenant = _require_active_request_tenant(request)
    return Canteen.objects.filter(tenant=tenant, is_active=True).order_by("name")


def get_canteen_detail(*, request, canteen_id: UUID) -> Canteen:
    tenant = _require_active_request_tenant(request)
    canteen = Canteen.objects.filter(
        id=canteen_id,
        tenant=tenant,
        is_active=True,
    ).first()
    if canteen is None:
        raise NotFound("Canteen not found.")
    return canteen


@transaction.atomic
def assign_canteen_admin(
    *,
    actor: User,
    target_user_id: UUID,
    canteen_id: UUID,
) -> tuple[User, AdminProvisioningAuditLog]:
    _ensure_active_actor(actor)
    if actor.role != UserRole.UNI_ADMIN or actor.tenant_id is None:
        raise PermissionDenied("Only UNI_ADMIN can assign a canteen administrator.")

    canteen = Canteen.objects.filter(id=canteen_id, is_active=True).first()
    if canteen is None:
        raise NotFound("Canteen not found.")
    if str(canteen.tenant_id) != str(actor.tenant_id):
        raise PermissionDenied("Cannot assign admin to a canteen in another tenant.")

    target_user = User.objects.filter(id=target_user_id).first()
    if target_user is None:
        raise NotFound("Target user not found.")
    if str(target_user.tenant_id) != str(actor.tenant_id):
        raise PermissionDenied("Target user does not belong to your tenant.")
    if target_user.role != UserRole.CANTEEN_ADMIN:
        raise ValidationError(
            {"target_user_id": "Target user must have the CANTEEN_ADMIN role."}
        )

    target_user.canteen_id = canteen.id
    target_user.save(update_fields=["canteen_id"])

    audit_log = AdminProvisioningAuditLog.objects.create(
        actor=actor,
        target_user=target_user,
        tenant=actor.tenant,
        assigned_role=UserRole.CANTEEN_ADMIN,
        canteen_id=canteen.id,
    )
    return target_user, audit_log
