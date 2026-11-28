from datetime import datetime
from uuid import UUID
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import (
    AuthenticationFailed,
    PermissionDenied,
    ValidationError,
)
from rest_framework_simplejwt.tokens import RefreshToken
from accounts.models import AdminProvisioningAuditLog, User, UserRole

CAMPUS_SELF_REGISTER_ROLES = {UserRole.STUDENT, UserRole.TEACHER}


def _generate_tokens_for_user(user: User) -> dict[str, str]:
    refresh = RefreshToken.for_user(user)

    custom_claims = {
        "role": user.role,
        "tenant_id": str(user.tenant_id) if user.tenant_id else None,
        "tenant_slug": user.tenant.slug if user.tenant else None,
        "canteen_id": str(user.canteen_id) if user.canteen_id else None,
    }
    for key, value in custom_claims.items():
        refresh[key] = value
        refresh.access_token[key] = value

    return {
        "refresh": str(refresh),
        "access": str(refresh.access_token),
    }


@transaction.atomic
def register_campus_user(
    *,
    request,
    email: str,
    password: str,
    full_name: str,
    role: str = UserRole.STUDENT,
) -> tuple[User, dict[str, str]]:
    tenant = getattr(request, "tenant", None)
    if tenant is None or not tenant.is_active:
        raise ValidationError(
            {"tenant": "An active tenant context is required for campus registration."}
        )

    if role not in CAMPUS_SELF_REGISTER_ROLES:
        raise PermissionDenied(
            "Self-registration is restricted to STUDENT and TEACHER accounts."
        )

    normalized_email = User.objects.normalize_email(email).lower().strip()
    if User.objects.filter(email=normalized_email).exists():
        raise ValidationError({"email": "A user with this email already exists."})

    user = User.objects.create_user(
        email=normalized_email,
        password=password,
        full_name=full_name.strip(),
        role=role,
        tenant=tenant,
    )
    tokens = _generate_tokens_for_user(user)
    return user, tokens


def authenticate_tenant_user(
    *,
    request,
    email: str,
    password: str,
) -> tuple[User, dict[str, str]]:
    normalized_email = User.objects.normalize_email(email).lower().strip()
    user = (
        User.objects.select_related("tenant")
        .filter(email=normalized_email)
        .first()
    )

    if user is None or not user.check_password(password) or not user.is_active:
        raise AuthenticationFailed("Invalid email or password.")

    if user.is_suspended:
        raise PermissionDenied("Your account is currently suspended.")

    tenant = getattr(request, "tenant", None)
    if user.role != UserRole.SUPER_ADMIN:
        if tenant is None or user.tenant_id != tenant.id:
            raise PermissionDenied(
                "Account does not belong to the requested university tenant."
            )

    tokens = _generate_tokens_for_user(user)
    return user, tokens


@transaction.atomic
def provision_privileged_user(
    *,
    actor: User,
    request,
    email: str,
    password: str,
    full_name: str,
    role: str,
    canteen_id: UUID | None = None,
) -> tuple[User, AdminProvisioningAuditLog]:
    if not actor or not actor.is_authenticated or not actor.is_active or actor.is_suspended:
        raise PermissionDenied("Active, unsuspended administrator credentials required.")

    normalized_email = User.objects.normalize_email(email).lower().strip()
    if User.objects.filter(email=normalized_email).exists():
        raise ValidationError({"email": "A user with this email already exists."})

    target_tenant = None
    assigned_canteen_id = None

    if actor.role == UserRole.SUPER_ADMIN:
        if role != UserRole.UNI_ADMIN:
            raise PermissionDenied(
                "SUPER_ADMIN can only provision UNI_ADMIN accounts."
            )
        request_tenant = getattr(request, "tenant", None)
        if request_tenant is None or not request_tenant.is_active:
            raise ValidationError(
                {"tenant": "Active tenant context is required to provision a UNI_ADMIN."}
            )
        target_tenant = request_tenant

    elif actor.role == UserRole.UNI_ADMIN:
        if role not in {UserRole.CANTEEN_ADMIN, UserRole.STAFF}:
            raise PermissionDenied(
                "UNI_ADMIN can only provision CANTEEN_ADMIN or STAFF accounts."
            )
        if actor.tenant is None or not actor.tenant.is_active:
            raise PermissionDenied("UNI_ADMIN must belong to an active tenant.")
        if canteen_id is None:
            raise ValidationError(
                {"canteen_id": "canteen_id is required when provisioning canteen roles."}
            )
        target_tenant = actor.tenant
        assigned_canteen_id = canteen_id

    else:
        raise PermissionDenied("You do not have permission to provision admin accounts.")

    target_user = User.objects.create_user(
        email=normalized_email,
        password=password,
        full_name=full_name.strip(),
        role=role,
        tenant=target_tenant,
        canteen_id=assigned_canteen_id,
    )

    audit_log = AdminProvisioningAuditLog.objects.create(
        actor=actor,
        target_user=target_user,
        tenant=target_tenant,
        assigned_role=role,
        canteen_id=assigned_canteen_id,
    )

    return target_user, audit_log


@transaction.atomic
def suspend_or_unsuspend_user(
    *,
    actor: User,
    target_user_id: UUID,
    suspended_until: datetime | None = None,
) -> User:
    if not actor or not actor.is_authenticated or not actor.is_active or actor.is_suspended:
        raise PermissionDenied("Active, unsuspended administrator credentials required.")

    if actor.role not in {UserRole.SUPER_ADMIN, UserRole.UNI_ADMIN}:
        raise PermissionDenied("Only SUPER_ADMIN or UNI_ADMIN can modify suspension status.")

    target_user = User.objects.filter(id=target_user_id).first()
    if target_user is None:
        raise ValidationError({"user_id": "Target user not found."})

    if actor.role == UserRole.UNI_ADMIN:
        if actor.tenant_id is None or target_user.tenant_id != actor.tenant_id:
            raise PermissionDenied("UNI_ADMIN can only manage users within their own tenant.")
        if target_user.role in {UserRole.SUPER_ADMIN, UserRole.UNI_ADMIN}:
            raise PermissionDenied("UNI_ADMIN cannot suspend peer or higher administrators.")

    if suspended_until is not None and suspended_until <= timezone.now():
        raise ValidationError(
            {"suspended_until": "Suspension timestamp must be in the future, or null to unsuspend."}
        )

    target_user.suspended_until = suspended_until
    target_user.save(update_fields=["suspended_until"])
    return target_user