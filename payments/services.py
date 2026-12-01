from decimal import Decimal, InvalidOperation
import hashlib
import hmac
import uuid

from django.conf import settings
from django.db import transaction
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from orders.models import Order, OrderStatus  # pyright: ignore[reportMissingImports]
from payments.models import PaymentProvider, PaymentStatus, PaymentTransaction, RefundRecord


def _get_webhook_secret() -> str:
    secret = getattr(settings, "PAYMENT_WEBHOOK_SECRET", None)
    if not secret:
        raise ValidationError("Payment webhook secret is not configured.")
    return secret


def compute_payment_signature(gateway_order_id: str, gateway_payment_id: str) -> str:
    """Compute the expected HMAC-SHA256 hex digest for a gateway payment callback."""
    secret = _get_webhook_secret()
    message = f"{gateway_order_id}|{gateway_payment_id}".encode("utf-8")
    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


def _build_receipt_payload(tx: PaymentTransaction, order: Order) -> dict:
    return {
        "transaction_id": str(tx.id),
        "gateway_order_id": tx.gateway_order_id,
        "gateway_payment_id": tx.gateway_payment_id,
        "status": tx.status,
        "amount": tx.amount,
        "currency": tx.currency,
        "provider": tx.provider,
        "order_id": str(order.id),
        "order_number": order.order_number,
        "order_status": order.status,
        "is_paid": order.is_paid,
        "pickup_token": order.pickup_token,
    }


def initiate_order_payment(*, request, user, order_id, provider=PaymentProvider.RAZORPAY) -> dict:
    """Validate order ownership/state and create an INITIATED PaymentTransaction."""
    tenant = getattr(request, "tenant", None)
    if tenant is None:
        raise ValidationError("Tenant context is required.")

    if provider not in PaymentProvider.values:
        raise ValidationError("Unsupported payment provider.")

    order = Order.objects.filter(id=order_id).first()
    if order is None:
        raise NotFound("Order not found.")

    if str(order.user_id) != str(user.id):
        raise ValidationError("You can only initiate payment for your own order.")
    if str(order.tenant_id) != str(tenant.id):
        raise ValidationError("Order does not belong to the active tenant.")
    if order.status != OrderStatus.PENDING_PAYMENT:
        raise ValidationError("Order must be in PENDING_PAYMENT status.")
    if order.is_paid:
        raise ValidationError("Order has already been paid.")

    gateway_order_id = f"gw_ord_{uuid.uuid4().hex[:16]}"
    tx = PaymentTransaction.objects.create(
        tenant=tenant,
        order=order,
        user=user,
        provider=provider,
        gateway_order_id=gateway_order_id,
        amount=order.total_amount,
        currency="INR",
        status=PaymentStatus.INITIATED,
    )

    return {
        "transaction_id": str(tx.id),
        "gateway_order_id": tx.gateway_order_id,
        "amount": tx.amount,
        "currency": tx.currency,
        "provider": tx.provider,
    }


@transaction.atomic
def verify_and_capture_payment(
    *,
    gateway_order_id: str,
    gateway_payment_id: str,
    signature: str = "",
    raw_payload: dict | None = None,
    actor=None,
    request=None,
) -> dict:
    """Verify HMAC-SHA256 signature, ownership, amount/currency, and capture payment idempotently."""
    tx = (
        PaymentTransaction.objects.select_for_update()
        .select_related("order")
        .filter(gateway_order_id=gateway_order_id)
        .first()
    )
    if tx is None:
        raise NotFound("Payment transaction not found.")

    if actor is not None:
        if str(tx.user_id) != str(actor.id):
            raise PermissionDenied("You do not have permission to verify this payment.")
        tenant = getattr(request, "tenant", None) if request is not None else None
        if tenant is not None and str(tx.tenant_id) != str(tenant.id):
            raise PermissionDenied("Payment does not belong to the active tenant.")

    expected_signature = compute_payment_signature(gateway_order_id, gateway_payment_id)
    if not hmac.compare_digest(expected_signature, signature or ""):
        raise ValidationError("Invalid payment signature.")

    if isinstance(raw_payload, dict):
        if "amount" in raw_payload and raw_payload["amount"] is not None:
            try:
                payload_amount = Decimal(str(raw_payload["amount"])).quantize(Decimal("0.01"))
            except (InvalidOperation, ValueError) as exc:
                raise ValidationError("Invalid payment amount in payload.") from exc
            if payload_amount != tx.amount:
                raise ValidationError("Payment amount mismatch.")
        if "currency" in raw_payload and raw_payload["currency"] is not None:
            if str(raw_payload["currency"]).strip().upper() != tx.currency.upper():
                raise ValidationError("Payment currency mismatch.")

    order = Order.objects.select_for_update().get(pk=tx.order_id)

    if tx.status == PaymentStatus.SUCCESS:
        return _build_receipt_payload(tx, order)

    if tx.status == PaymentStatus.REFUNDED:
        raise ValidationError("Cannot capture a refunded transaction.")

    tx.gateway_payment_id = gateway_payment_id
    tx.status = PaymentStatus.SUCCESS
    if raw_payload is not None:
        tx.raw_payload = raw_payload
    tx.save(update_fields=["gateway_payment_id", "status", "raw_payload", "updated_at"])

    order.is_paid = True
    order.status = OrderStatus.PLACED
    order.save(update_fields=["is_paid", "status"])

    return _build_receipt_payload(tx, order)


@transaction.atomic
def process_order_refund(*, actor, order_id, reason: str) -> dict:
    """Issue a refund for a paid, cancelled order by an authorized tenant/canteen admin."""
    order = Order.objects.select_for_update().filter(id=order_id).first()
    if order is None:
        raise NotFound("Order not found.")

    role = getattr(actor, "role", None)
    same_tenant = str(actor.tenant_id) == str(order.tenant_id)
    is_uni_admin = role == "UNI_ADMIN" and same_tenant
    is_canteen_admin = (
        role == "CANTEEN_ADMIN"
        and same_tenant
        and actor.canteen_id is not None
        and str(actor.canteen_id) == str(order.canteen_id)
    )
    if not (is_uni_admin or is_canteen_admin):
        raise PermissionDenied("You are not authorized to refund this order.")

    if not order.is_paid:
        raise ValidationError("Only paid orders can be refunded.")
    if order.status != OrderStatus.CANCELLED:
        raise ValidationError("Order must be in CANCELLED status to process a refund.")

    cleaned_reason = (reason or "").strip()
    if not cleaned_reason:
        raise ValidationError("Refund reason is required.")

    tx = (
        PaymentTransaction.objects.select_for_update()
        .filter(order=order, status=PaymentStatus.SUCCESS)
        .first()
    )
    if tx is None:
        if PaymentTransaction.objects.filter(order=order, status=PaymentStatus.REFUNDED).exists():
            raise ValidationError("Payment for this order has already been refunded.")
        raise ValidationError("No captured payment transaction found for this order.")

    tx.status = PaymentStatus.REFUNDED
    tx.save(update_fields=["status", "updated_at"])

    refund = RefundRecord.objects.create(
        transaction=tx,
        initiated_by=actor,
        amount=tx.amount,
        reason=cleaned_reason,
        gateway_refund_id=f"gw_ref_{uuid.uuid4().hex[:16]}",
    )

    return {
        "refund_id": str(refund.id),
        "transaction_id": str(tx.id),
        "order_id": str(order.id),
        "order_number": order.order_number,
        "amount": refund.amount,
        "currency": tx.currency,
        "reason": refund.reason,
        "gateway_refund_id": refund.gateway_refund_id,
        "status": tx.status,
        "created_at": refund.created_at,
    }


def list_user_payment_history(*, request, user):
    """Return all PaymentTransaction records for user scoped strictly to request.tenant."""
    tenant = getattr(request, "tenant", None)
    if tenant is None:
        raise ValidationError("Tenant context is required.")

    return (
        PaymentTransaction.objects.filter(user=user, tenant=tenant)
        .select_related("order", "refund")
        .order_by("-created_at")
    )
