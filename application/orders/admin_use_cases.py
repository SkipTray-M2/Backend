"""Canteen Admin order use cases: MarkOrderNoShow (PRD 3B)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable
from uuid import UUID

from application.common.uow import UnitOfWork
from application.ports import (
    AccountRepository,
    NotificationRepository,
    OrderRepository,
    PushNotificationGateway,
)
from domain.accounts.policies import StrikePolicy
from domain.common.exceptions import ForbiddenDomainException, NotFoundDomainException
from domain.orders.state_machine import ensure_no_show_eligible


class MarkOrderNoShowUseCase:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        order_repo: OrderRepository,
        account_repo: AccountRepository,
        notification_repo: NotificationRepository,
        push_gateway: PushNotificationGateway,
    ) -> None:
        self._uow_factory = uow_factory
        self._order_repo = order_repo
        self._account_repo = account_repo
        self._notification_repo = notification_repo
        self._push_gateway = push_gateway

    def execute(
        self,
        *,
        tenant_id: UUID,
        actor_id: UUID,
        actor_canteen_id: UUID,
        order_id: UUID,
        now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        current_utc = now_utc or datetime.now(timezone.utc)
        with self._uow_factory():
            order = self._order_repo.get_order_by_id(order_id, for_update=True)
            if order is None or order["tenant_id"] != tenant_id:
                raise NotFoundDomainException("Order not found.", code="ORDER_NOT_FOUND")
            if order["canteen_id"] != actor_canteen_id:
                raise ForbiddenDomainException("Cannot mark no-show for another canteen's order.")

            ensure_no_show_eligible(
                current_status=order["status"],
                target_ready_by_time=order["target_ready_by_time"],
                now_utc=current_utc,
            )

            student_profile = self._account_repo.get_profile(order["user_id"], for_update=True)
            if student_profile is None:
                raise NotFoundDomainException("Consumer profile not found.", code="PROFILE_NOT_FOUND")

            strikes_before = int(student_profile.get("strike_count", 0))
            strikes_after, suspended_until_after = StrikePolicy.apply_no_show_strike(
                strike_count=strikes_before,
                suspended_until=student_profile.get("suspended_until"),
                now_utc=current_utc,
            )

            updated_order = self._order_repo.update_order_status(order_id=order_id, status="NO_SHOW")
            self._account_repo.update_profile_strikes(
                user_id=order["user_id"],
                strike_count=strikes_after,
                suspended_until=suspended_until_after,
            )
            self._account_repo.record_strike_audit(
                tenant_id=tenant_id,
                actor_id=actor_id,
                student_id=order["user_id"],
                order_id=order_id,
                action="NO_SHOW_STRIKE",
                strikes_before=strikes_before,
                strikes_after=strikes_after,
                suspended_until_after=suspended_until_after,
            )

            body = (
                f"Order #{order.get('order_number')} was marked NO_SHOW. "
                f"Strike count: {strikes_after}/3."
            )
            if suspended_until_after is not None and strikes_after >= StrikePolicy.SUSPENSION_THRESHOLD:
                body += " Account suspended for 7 days."

            self._notification_repo.create_notification(
                user_id=order["user_id"],
                order_id=order_id,
                order_number=order.get("order_number"),
                status="NO_SHOW",
                title="No-Show Strike Issued",
                message=body,
            )

        tokens = self._notification_repo.list_user_device_tokens(user_id=order["user_id"])
        if tokens:
            try:
                self._push_gateway.send_push(
                    tokens=tokens,
                    title="No-Show Strike Issued",
                    body=body,
                    data={"order_id": str(order_id)},
                )
            except Exception:
                pass

        return {
            "order": updated_order,
            "strikes_before": strikes_before,
            "strikes_after": strikes_after,
            "suspended_until": suspended_until_after,
        }
