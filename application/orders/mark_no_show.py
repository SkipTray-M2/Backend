"""Use case for No-Show order transition, strike increment, 7-day suspension, and audit."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone as dt_timezone
from uuid import UUID

from application.common.uow import UnitOfWork
from application.ports import CanteenOrderNoShowRepository
from domain.common.exceptions import (
    ConflictDomainException,
    ForbiddenDomainException,
    NotFoundDomainException,
)


def mark_no_show(
    *,
    actor,
    order_id: UUID,
    order_repo: CanteenOrderNoShowRepository,
    uow: UnitOfWork,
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

    now = datetime.now(dt_timezone.utc)

    with uow:
        order = order_repo.get_order_for_update(
            order_id=order_id,
            tenant_id=actor.tenant_id,
            canteen_id=actor.canteen_id,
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

        consumer = order_repo.get_consumer_for_update(
            user_id=order.user_id,
            tenant_id=actor.tenant_id,
        )
        if consumer is None:
            raise NotFoundDomainException("Consumer profile not found.", code="PROFILE_NOT_FOUND")

        order_repo.mark_order_no_show(order)

        next_strikes = (consumer.strike_count or 0) + 1
        suspended_until = now + timedelta(days=7) if next_strikes >= 3 else None
        is_suspended_now = suspended_until is not None
        order_repo.increment_consumer_strike(consumer, suspended_until=suspended_until)

        title = "Order Marked as No-Show"
        body = (
            f"Your order was not collected and received a strike ({consumer.strike_count}/3)."
            + (" Your account has been suspended for 7 days." if is_suspended_now else "")
        )
        order_repo.record_strike_and_notification(
            tenant_id=actor.tenant_id,
            canteen_id=actor.canteen_id,
            user_id=consumer.id,
            order_id=order.id,
            actor_id=actor.id,
            strike_count_after=consumer.strike_count,
            reason=(reason or "Order not collected within 15 minutes of ready time.").strip()[:255],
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
