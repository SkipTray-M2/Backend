"""Application-layer use cases for Kitchen & Counter Staff operations (PRD 2B)."""

from datetime import timedelta
from uuid import UUID

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.utils import timezone

from accounts.models import User
from canteens.models import InventoryProduct, MenuItem
from orders.domain.exceptions import (
    CanteenScopeException,
    DomainValidationException,
    InvalidOrderTransitionException,
    InvalidOTPException,
    OTPLockedException,
)
from orders.domain.otp import validate_challenge_state, verify_otp_digest
from orders.domain.state_machine import validate_transition
from orders.models import (
    OTPChallengeStatus,
    Order,
    OrderCollectionOverride,
    OrderDelayLog,
    OrderOTPChallenge,
    OrderSecurityAuditLog,
    OrderStatus,
    SecurityAuditAction,
    UserNotification,
)


def _assert_canteen_scope(actor: User, target_canteen_id: UUID) -> None:
    if actor.canteen_id is None or str(actor.canteen_id) != str(target_canteen_id):
        raise CanteenScopeException("Actor does not belong to the target canteen.")


def _notify_order_user(order: Order, *, notification_type: str, title: str, body: str) -> None:
    UserNotification.objects.create(
        user=order.user,
        order=order,
        notification_type=notification_type,
        title=title,
        body=body,
    )


def get_kitchen_queue(*, actor: User) -> dict:
    """CQRS read projection of active canteen orders, explicitly excluding otp_hash."""
    if actor.canteen_id is None:
        raise CanteenScopeException("Actor is not assigned to any canteen.")

    active_statuses = [
        OrderStatus.PLACED,
        OrderStatus.ACCEPTED,
        OrderStatus.PREPARING,
        OrderStatus.READY,
    ]
    orders = (
        Order.objects.filter(canteen_id=actor.canteen_id, status__in=active_statuses)
        .select_related("user")
        .prefetch_related("items__menu_item")
        .order_by("created_at")
    )

    metrics = {s: 0 for s in active_statuses}
    serialized_orders = []
    for order in orders:
        metrics[order.status] = metrics.get(order.status, 0) + 1
        serialized_orders.append(
            {
                "id": str(order.id),
                "status": order.status,
                "slot_label": order.slot_label,
                "target_ready_by_time": (
                    order.target_ready_by_time.isoformat() if order.target_ready_by_time else None
                ),
                "total_amount": str(order.total_amount),
                "customer_name": order.user.full_name,
                "created_at": order.created_at.isoformat(),
                "items": [
                    {
                        "id": str(item.id),
                        "menu_item_id": str(item.menu_item_id),
                        "name": item.menu_item.name,
                        "quantity": item.quantity,
                        "unit_price": str(item.unit_price),
                    }
                    for item in order.items.all()
                ],
            }
        )

    return {
        "canteen_id": str(actor.canteen_id),
        "metrics": metrics,
        "total_active": len(serialized_orders),
        "orders": serialized_orders,
    }


@transaction.atomic
def transition_order_status(
    *,
    actor: User,
    order_id: UUID,
    target_status: str,
    cancellation_reason: str = "",
) -> Order:
    order = Order.objects.select_for_update().filter(id=order_id).first()
    if order is None:
        raise DomainValidationException("Order not found.", code="NOT_FOUND", status_code=404)

    _assert_canteen_scope(actor, order.canteen_id)
    timestamp_field = validate_transition(
        order.status,
        target_status,
        via_pickup_flow=False,
    )

    now_utc = timezone.now()
    order.status = target_status
    if timestamp_field:
        setattr(order, timestamp_field, now_utc)

    if target_status == OrderStatus.REJECTED:
        order.cancellation_reason = (cancellation_reason or "").strip()
        for item in order.items.select_related("menu_item").all():
            inv = InventoryProduct.objects.select_for_update().filter(
                menu_item_id=item.menu_item_id
            ).first()
            if inv is not None:
                inv.current_stock += item.quantity
                inv.save(update_fields=["current_stock", "updated_at"])

    order.save()
    _notify_order_user(
        order,
        notification_type="ORDER_STATUS",
        title=f"Order {target_status.title()}",
        body=f"Your order status is now {target_status}.",
    )
    return order


@transaction.atomic
def batch_prepare_orders(*, actor: User, order_ids: list[UUID]) -> list[Order]:
    if not order_ids:
        raise DomainValidationException("order_ids cannot be empty.")

    unique_ids = sorted({str(oid) for oid in order_ids})
    orders = list(
        Order.objects.select_for_update()
        .filter(id__in=unique_ids)
        .order_by("id")
    )
    if len(orders) != len(unique_ids):
        raise DomainValidationException("One or more orders were not found.", code="NOT_FOUND", status_code=404)

    for order in orders:
        _assert_canteen_scope(actor, order.canteen_id)
        if order.status != OrderStatus.ACCEPTED:
            raise InvalidOrderTransitionException(
                f"Order {order.id} has status '{order.status}'; all orders in batch must be ACCEPTED."
            )

    now_utc = timezone.now()
    for order in orders:
        order.status = OrderStatus.PREPARING
        order.preparation_started_at = now_utc
    Order.objects.bulk_update(orders, ["status", "preparation_started_at", "updated_at"])

    for order in orders:
        _notify_order_user(
            order,
            notification_type="ORDER_STATUS",
            title="Order Preparing",
            body="Your order is now being prepared.",
        )

    return orders


@transaction.atomic
def broadcast_prep_delay_alert(
    *,
    actor: User,
    slot_label: str,
    delay_minutes: int,
    reason: str,
) -> int:
    if actor.canteen_id is None:
        raise CanteenScopeException("Actor is not assigned to any canteen.")
    if delay_minutes <= 0:
        raise DomainValidationException("delay_minutes must be positive.")

    active_orders = list(
        Order.objects.select_for_update().filter(
            canteen_id=actor.canteen_id,
            slot_label=slot_label,
            status__in=[OrderStatus.PLACED, OrderStatus.ACCEPTED, OrderStatus.PREPARING],
        )
    )
    now_utc = timezone.now()
    delta = timedelta(minutes=delay_minutes)
    for order in active_orders:
        base_time = order.target_ready_by_time or now_utc
        order.target_ready_by_time = base_time + delta
        order.save(update_fields=["target_ready_by_time", "updated_at"])
        OrderDelayLog.objects.create(
            order=order,
            canteen_id=actor.canteen_id,
            actor=actor,
            slot_label=slot_label,
            delay_minutes=delay_minutes,
            reason=reason.strip(),
        )
        _notify_order_user(
            order,
            notification_type="DELAY_ALERT",
            title="Preparation Delay Alert",
            body=f"Your order for {slot_label} is delayed by {delay_minutes} minutes: {reason.strip()}",
        )

    return len(active_orders)


def verify_pickup_otp(*, actor: User, order_id: UUID, otp_code: str) -> Order:
    """
    Verify 6-digit pickup OTP.
    Commits failed attempt increments (and 5-attempt lockout) BEFORE raising 422/423.
    """
    failure_exc: Exception | None = None

    with transaction.atomic():
        order = Order.objects.select_for_update().filter(id=order_id).first()
        if order is None:
            raise DomainValidationException("Order not found.", code="NOT_FOUND", status_code=404)

        _assert_canteen_scope(actor, order.canteen_id)
        if order.status != OrderStatus.READY:
            raise InvalidOrderTransitionException(
                f"Order must be READY for pickup verification (current: {order.status})."
            )

        challenge = (
            OrderOTPChallenge.objects.select_for_update()
            .filter(order=order)
            .first()
        )
        if challenge is None:
            raise DomainValidationException("OTP challenge not found for order.", code="NOT_FOUND", status_code=404)

        now_utc = timezone.now()
        validate_challenge_state(
            status=challenge.status,
            attempts=challenge.attempts,
            max_attempts=challenge.max_attempts,
            expires_at=challenge.expires_at,
            now_utc=now_utc,
        )

        if verify_otp_digest(otp_code, challenge.otp_hash):
            challenge.status = OTPChallengeStatus.USED
            challenge.save(update_fields=["status", "updated_at"])

            order.status = OrderStatus.COLLECTED
            order.collected_at = now_utc
            order.otp_used_at = now_utc
            order.save(update_fields=["status", "collected_at", "otp_used_at", "updated_at"])

            OrderSecurityAuditLog.objects.create(
                tenant=order.tenant,
                canteen_id=order.canteen_id,
                order=order,
                actor=actor,
                action_type=SecurityAuditAction.VERIFICATION_SUCCESS,
                details={"attempts_used": challenge.attempts},
            )
            return order

        # Mismatch: increment attempts and commit before raising 422/423
        challenge.attempts += 1
        if challenge.attempts >= challenge.max_attempts:
            challenge.status = OTPChallengeStatus.LOCKED
            action_type = SecurityAuditAction.OTP_LOCKED
            failure_exc = OTPLockedException(
                "OTP challenge locked after 5 failed attempts."
            )
        else:
            action_type = SecurityAuditAction.VERIFICATION_FAILED
            failure_exc = InvalidOTPException(
                f"Invalid OTP code ({challenge.attempts}/{challenge.max_attempts} attempts)."
            )

        challenge.save(update_fields=["attempts", "status", "updated_at"])
        OrderSecurityAuditLog.objects.create(
            tenant=order.tenant,
            canteen_id=order.canteen_id,
            order=order,
            actor=actor,
            action_type=action_type,
            details={"attempts": challenge.attempts, "max_attempts": challenge.max_attempts},
        )

    assert failure_exc is not None
    raise failure_exc


@transaction.atomic
def reset_otp_attempts(*, actor: User, order_id: UUID, reason: str) -> OrderOTPChallenge:
    order = Order.objects.select_for_update().filter(id=order_id).first()
    if order is None:
        raise DomainValidationException("Order not found.", code="NOT_FOUND", status_code=404)

    _assert_canteen_scope(actor, order.canteen_id)
    challenge = OrderOTPChallenge.objects.select_for_update().filter(order=order).first()
    if challenge is None:
        raise DomainValidationException("OTP challenge not found.", code="NOT_FOUND", status_code=404)

    challenge.attempts = 0
    challenge.status = OTPChallengeStatus.ACTIVE
    challenge.save(update_fields=["attempts", "status", "updated_at"])

    OrderSecurityAuditLog.objects.create(
        tenant=order.tenant,
        canteen_id=order.canteen_id,
        order=order,
        actor=actor,
        action_type=SecurityAuditAction.MANUAL_LOCKOUT_RESET,
        details={"reason": reason.strip()},
    )
    return challenge


@transaction.atomic
def manual_collection_override(*, actor: User, order_id: UUID, reason: str) -> Order:
    cleaned_reason = (reason or "").strip()
    if len(cleaned_reason) < 5:
        raise DomainValidationException(
            "Override reason must be at least 5 characters.",
        )

    order = Order.objects.select_for_update().filter(id=order_id).first()
    if order is None:
        raise DomainValidationException("Order not found.", code="NOT_FOUND", status_code=404)

    _assert_canteen_scope(actor, order.canteen_id)
    validate_transition(order.status, OrderStatus.COLLECTED, via_pickup_flow=True)

    now_utc = timezone.now()
    order.status = OrderStatus.COLLECTED
    order.collected_at = now_utc
    order.otp_used_at = now_utc
    order.save(update_fields=["status", "collected_at", "otp_used_at", "updated_at"])

    OrderCollectionOverride.objects.create(
        order=order,
        canteen=order.canteen,
        actor=actor,
        reason=cleaned_reason,
    )
    OrderSecurityAuditLog.objects.create(
        tenant=order.tenant,
        canteen_id=order.canteen_id,
        order=order,
        actor=actor,
        action_type=SecurityAuditAction.COLLECTION_OVERRIDE,
        details={"reason": cleaned_reason},
    )
    return order


@transaction.atomic
def tag_item_as_special(
    *,
    actor: User,
    item_id: UUID,
    is_special: bool,
    special_tag: str | None = None,
    special_expires_at=None,
) -> MenuItem:
    item = MenuItem.objects.select_for_update().filter(id=item_id).first()
    if item is None:
        raise DomainValidationException("Menu item not found.", code="NOT_FOUND", status_code=404)

    _assert_canteen_scope(actor, item.canteen_id)
    try:
        item.set_special(
            is_special=is_special,
            special_tag=special_tag,
            special_expires_at=special_expires_at,
        )
    except DjangoValidationError as exc:
        raise DomainValidationException(exc.messages[0])
    item.save(update_fields=["is_special", "special_tag", "special_expires_at", "updated_at"])
    return item


@transaction.atomic
def toggle_item_sold_out(*, actor: User, item_id: UUID, is_sold_out: bool) -> MenuItem:
    item = MenuItem.objects.select_for_update().filter(id=item_id).first()
    if item is None:
        raise DomainValidationException("Menu item not found.", code="NOT_FOUND", status_code=404)

    _assert_canteen_scope(actor, item.canteen_id)
    item.set_sold_out(is_sold_out)
    item.save(update_fields=["is_sold_out", "updated_at"])
    return item
