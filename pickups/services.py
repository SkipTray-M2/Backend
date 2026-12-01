import hashlib
import hmac
import secrets
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from canteens.models import Canteen
from orders.models import Order
from pickups.models import PickupAction, PickupAuditLog, PickupToken, PickupTokenStatus
from pickups.permissions import user_can_operate_canteen


def _assert_active_actor(actor, tenant=None) -> None:
    if not actor or not getattr(actor, "is_authenticated", False) or not actor.is_active:
        raise PermissionDenied("Authentication required.")

    if getattr(actor, "suspended_until", None) and actor.suspended_until > timezone.now():
        raise PermissionDenied("Your account is currently suspended.")

    if not getattr(actor, "tenant_id", None):
        raise PermissionDenied("User is not associated with a tenant.")

    if tenant is not None and str(actor.tenant_id) != str(tenant.id):
        raise PermissionDenied("Cross-tenant access is denied.")


def _generate_unique_otp(canteen_id) -> str:
    """
    Generates a cryptographically random 6-digit numeric OTP unique among
    currently ACTIVE tokens in the specified canteen.
    """
    active_otps = set(
        PickupToken.objects.filter(
            canteen_id=canteen_id,
            status=PickupTokenStatus.ACTIVE,
        ).values_list("otp_code", flat=True)
    )

    for _ in range(50):
        candidate = f"{secrets.randbelow(1_000_000):06d}"
        if candidate not in active_otps:
            return candidate

    raise ValidationError("Unable to allocate a unique OTP for this canteen right now.")


def _generate_signed_qr_payload(*, tenant_id, canteen_id, order_id, otp_code) -> str:
    """
    Produces a deterministic-structure, HMAC-signed payload <= 128 chars.
    Format: stp1:<order_uuid_hex>:<nonce_16>:<sig_32> (total = 5 + 32 + 1 + 16 + 1 + 32 = 87 chars).
    """
    nonce = secrets.token_hex(8)
    raw = f"{tenant_id}:{canteen_id}:{order_id}:{otp_code}:{nonce}".encode("utf-8")
    secret_key = settings.SECRET_KEY.encode("utf-8")
    signature = hmac.new(secret_key, raw, hashlib.sha256).hexdigest()[:32]
    return f"stp1:{order_id.hex}:{nonce}:{signature}"


@transaction.atomic
def issue_pickup_token(*, actor, order_id, ttl_minutes: int = 30, tenant=None) -> PickupToken:
    _assert_active_actor(actor, tenant=tenant)

    if ttl_minutes <= 0:
        raise ValidationError({"ttl_minutes": "TTL must be greater than zero."})

    try:
        order = Order.objects.select_for_update().select_related("canteen", "tenant").get(
            id=order_id,
            tenant_id=actor.tenant_id,
        )
    except Order.DoesNotExist as exc:
        raise NotFound("Order not found in your tenant.") from exc

    if not user_can_operate_canteen(actor, order.canteen_id, tenant_id=actor.tenant_id):
        raise PermissionDenied("You are not authorized to issue pickup tokens for this canteen.")

    if order.status != "READY_FOR_PICKUP":
        raise ValidationError(
            f"Cannot issue pickup token while order status is '{order.status}'. "
            "Order must be READY_FOR_PICKUP."
        )

    now = timezone.now()
    expires_at = now + timedelta(minutes=ttl_minutes)
    otp_code = _generate_unique_otp(order.canteen_id)
    qr_payload = _generate_signed_qr_payload(
        tenant_id=order.tenant_id,
        canteen_id=order.canteen_id,
        order_id=order.id,
        otp_code=otp_code,
    )

    existing_token = (
        PickupToken.objects.select_for_update()
        .filter(order_id=order.id)
        .first()
    )

    if existing_token:
        if existing_token.status == PickupTokenStatus.VERIFIED:
            raise ValidationError("Pickup token for this order has already been verified.")

        existing_token.otp_code = otp_code
        existing_token.qr_payload = qr_payload
        existing_token.status = PickupTokenStatus.ACTIVE
        existing_token.expires_at = expires_at
        existing_token.verified_at = None
        existing_token.verified_by = None
        existing_token.save(
            update_fields=[
                "otp_code",
                "qr_payload",
                "status",
                "expires_at",
                "verified_at",
                "verified_by",
                "updated_at",
            ]
        )
        token = existing_token
        note = f"Refreshed pickup token (OTP {otp_code}, expires {expires_at.isoformat()})."
    else:
        token = PickupToken.objects.create(
            tenant_id=order.tenant_id,
            canteen_id=order.canteen_id,
            order=order,
            otp_code=otp_code,
            qr_payload=qr_payload,
            status=PickupTokenStatus.ACTIVE,
            expires_at=expires_at,
        )
        note = f"Issued pickup token (OTP {otp_code}, expires {expires_at.isoformat()})."

    PickupAuditLog.objects.create(
        tenant_id=order.tenant_id,
        pickup_token=token,
        actor=actor,
        action=PickupAction.ISSUED,
        notes=note,
    )

    return token


@transaction.atomic
def get_student_pickup_token(*, actor, order_id, tenant=None) -> PickupToken:
    _assert_active_actor(actor, tenant=tenant)

    if actor.role not in ("STUDENT", "TEACHER"):
        raise PermissionDenied("Only students or teachers can retrieve their pickup tokens.")

    try:
        order = Order.objects.get(id=order_id, tenant_id=actor.tenant_id)
    except Order.DoesNotExist as exc:
        raise NotFound("Order not found.") from exc

    if str(order.user_id) != str(actor.id):
        raise PermissionDenied("You can only view pickup tokens for your own orders.")

    try:
        token = PickupToken.objects.select_for_update().select_related("order", "canteen").get(
            order=order,
            tenant_id=actor.tenant_id,
        )
    except PickupToken.DoesNotExist as exc:
        raise NotFound("No pickup token has been issued for this order yet.") from exc

    now = timezone.now()
    if token.status == PickupTokenStatus.ACTIVE and now > token.expires_at:
        token.status = PickupTokenStatus.EXPIRED
        token.save(update_fields=["status", "updated_at"])
        PickupAuditLog.objects.create(
            tenant_id=token.tenant_id,
            pickup_token=token,
            actor=actor,
            action=PickupAction.EXPIRED,
            notes="Token automatically marked EXPIRED upon customer retrieval.",
        )

    return token


def verify_pickup_token(
    *,
    actor,
    canteen_id,
    otp_code: str = "",
    qr_payload: str = "",
    tenant=None,
) -> PickupToken:
    _assert_active_actor(actor, tenant=tenant)

    otp_code = (otp_code or "").strip()
    qr_payload = (qr_payload or "").strip()

    if not otp_code and not qr_payload:
        raise ValidationError("Provide either 'otp_code' or 'qr_payload' to verify pickup.")

    try:
        canteen = Canteen.objects.get(id=canteen_id, tenant_id=actor.tenant_id)
    except Canteen.DoesNotExist as exc:
        raise NotFound("Canteen not found in your tenant.") from exc

    if not user_can_operate_canteen(actor, canteen.id, tenant_id=actor.tenant_id):
        raise PermissionDenied("You are not authorized to verify pickups at this canteen.")

    rejection_error: str | None = None
    token: PickupToken | None = None

    with transaction.atomic():
        base_qs = PickupToken.objects.select_for_update().select_related("order", "canteen").filter(
            tenant_id=actor.tenant_id,
            canteen_id=canteen.id,
        )

        if qr_payload:
            token = base_qs.filter(qr_payload=qr_payload).first()
        else:
            # Prefer ACTIVE token if historical expired/cancelled tokens reused the same 6-digit code
            token = (
                base_qs.filter(otp_code=otp_code, status=PickupTokenStatus.ACTIVE).first()
                or base_qs.filter(otp_code=otp_code).order_by("-created_at").first()
            )

        if not token:
            raise NotFound("Invalid pickup token or OTP for this canteen.")

        now = timezone.now()

        if token.status == PickupTokenStatus.VERIFIED:
            PickupAuditLog.objects.create(
                tenant_id=token.tenant_id,
                pickup_token=token,
                actor=actor,
                action=PickupAction.FAILED_ATTEMPT,
                notes="Verification rejected: token was already verified.",
            )
            rejection_error = "This pickup token has already been verified."
        elif token.status == PickupTokenStatus.CANCELLED:
            PickupAuditLog.objects.create(
                tenant_id=token.tenant_id,
                pickup_token=token,
                actor=actor,
                action=PickupAction.FAILED_ATTEMPT,
                notes="Verification rejected: token is cancelled.",
            )
            rejection_error = "This pickup token has been cancelled."
        elif token.status == PickupTokenStatus.EXPIRED or now > token.expires_at:
            if token.status != PickupTokenStatus.EXPIRED:
                token.status = PickupTokenStatus.EXPIRED
                token.save(update_fields=["status", "updated_at"])

            PickupAuditLog.objects.create(
                tenant_id=token.tenant_id,
                pickup_token=token,
                actor=actor,
                action=PickupAction.EXPIRED,
                notes=f"Verification rejected: token expired at {token.expires_at.isoformat()}.",
            )
            rejection_error = "This pickup token has expired. Please reissue a new token."
        else:
            order = Order.objects.select_for_update().get(id=token.order_id)
            if order.status != "READY_FOR_PICKUP":
                PickupAuditLog.objects.create(
                    tenant_id=token.tenant_id,
                    pickup_token=token,
                    actor=actor,
                    action=PickupAction.FAILED_ATTEMPT,
                    notes=f"Verification rejected: underlying order status is '{order.status}'.",
                )
                rejection_error = (
                    f"Cannot complete pickup because order status is '{order.status}'."
                )
            else:
                token.status = PickupTokenStatus.VERIFIED
                token.verified_at = now
                token.verified_by = actor
                token.save(update_fields=["status", "verified_at", "verified_by", "updated_at"])

                order.status = "COMPLETED"
                order.save(update_fields=["status"])

                PickupAuditLog.objects.create(
                    tenant_id=token.tenant_id,
                    pickup_token=token,
                    actor=actor,
                    action=PickupAction.VERIFIED,
                    notes=f"Pickup verified at counter; order {order.order_number} marked COMPLETED.",
                )

    if rejection_error is not None:
        raise ValidationError(rejection_error)

    return token


def get_canteen_pickup_queue(*, actor, canteen_id, tenant=None):
    _assert_active_actor(actor, tenant=tenant)

    try:
        canteen = Canteen.objects.get(id=canteen_id, tenant_id=actor.tenant_id)
    except Canteen.DoesNotExist as exc:
        raise NotFound("Canteen not found in your tenant.") from exc

    if not user_can_operate_canteen(actor, canteen.id, tenant_id=actor.tenant_id):
        raise PermissionDenied("You are not authorized to view this canteen's pickup queue.")

    now = timezone.now()
    return (
        PickupToken.objects.select_related("order", "order__user", "canteen")
        .filter(
            tenant_id=actor.tenant_id,
            canteen_id=canteen.id,
            status=PickupTokenStatus.ACTIVE,
            expires_at__gt=now,
        )
        .order_by("created_at")
    )