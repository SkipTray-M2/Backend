"""Use case for No-Show order transition, strike increment, 7-day suspension, and audit."""

from __future__ import annotations

from datetime import timedelta
from uuid import UUID
import uuid

from django.utils import timezone

from domain.common.exceptions import (
    ConflictDomainException,
    ForbiddenDomainException,
    NotFoundDomainException,
)
from infrastructure.persistence.models import (
    PublicCanteenOrder,
    PublicProfile,
    PublicStrikeAudit,
    PublicUserNotification,
)
from infrastructure.persistence.uow import DjangoUnitOfWork


def mark_no_show(
    *,
    actor,
    order_id: UUID,
    reason: str = "",
    push_dispatcher=None,
) -> dict:
    """
    Lock READY order (past target_ready_by_time + 15m) and consumer profile,
    transition to NO_SHOW, increment strike_count (suspending 7 days at >= 3 strikes),
    log NO_SHOW_STRIKE in strike_audit, and dispatch notification/push.
    """
    if getattr(actor, "canteen_id", None) is None:
        raise ForbiddenDomainException("Canteen assignment is required.")

    now = timezone.now()

    with DjangoUnitOfWork():
        order = (
            PublicCanteenOrder.objects.select_for_update()
            .filter(
                id=order_id,
                tenant_id=actor.tenant_id,
                canteen_id=actor.canteen_id,
            )
            .first()
        )
        if order is None:
            raise NotFoundDomainException("Order not found in your canteen.", code="ORDER_NOT_FOUND")

        if order.status != "READY":
            raise ConflictDomainException(
                "Only READY orders can be marked as NO_SHOW.",
                code="INVALID_ORDER_STATE",
            )

        if order.target_ready_by_time is None or now <= order.target_ready_by_time + timedelta(minutes=15):
            raise ConflictDomainException(
                "Order cannot be marked NO_SHOW until 15 minutes past target_ready_by_time.",
                code="NO_SHOW_GRACE_PERIOD_ACTIVE",
            )

        consumer = (
            PublicProfile.objects.select_for_update()
            .filter(id=order.user_id, tenant_id=actor.tenant_id)
            .first()
        )
        if consumer is None:
            raise NotFoundDomainException("Consumer profile not found.", code="PROFILE_NOT_FOUND")

        order.status = "NO_SHOW"
        order.save(update_fields=["status"])

        consumer.strike_count = (consumer.strike_count or 0) + 1
        is_suspended_now = False
        if consumer.strike_count >= 3:
            consumer.suspended_until = now + timedelta(days=7)
            is_suspended_now = True
        consumer.save(update_fields=["strike_count", "suspended_until"])

        PublicStrikeAudit.objects.create(
            id=uuid.uuid4(),
            tenant_id=actor.tenant_id,
            canteen_id=actor.canteen_id,
            user_id=consumer.id,
            order_id=order.id,
            actor_id=actor.id,
            action="NO_SHOW_STRIKE",
            strike_count_after=consumer.strike_count,
            reason=(reason or "Order not collected within 15 minutes of ready time.").strip()[:255],
        )

        title = "Order Marked as No-Show"
        body = (
            f"Your order was not collected and received a strike ({consumer.strike_count}/3)."
            + (" Your account has been suspended for 7 days." if is_suspended_now else "")
        )
        PublicUserNotification.objects.create(
            id=uuid.uuid4(),
            tenant_id=actor.tenant_id,
            user_id=consumer.id,
            order_id=order.id,
            notification_type="NO_SHOW_STRIKE",
            title=title,
            body=body,
        )

    if push_dispatcher is not None:
        push_dispatcher(
            user_id=consumer.id,
            title=title,
            body=body,
            data={"order_id": str(order.id), "strike_count": consumer.strike_count},
        )

    return {
        "order_id": order.id,
        "status": order.status,
        "user_id": consumer.id,
        "strike_count": consumer.strike_count,
        "suspended_until": consumer.suspended_until,
    }
