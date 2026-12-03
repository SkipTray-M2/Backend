"""Application use case for PRD 3B No-Show Transition and Student Strike Escalation."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import UUID

from application.canteens.admin_menu import AdminActor
from application.common.uow import UnitOfWork
from application.orders.place_order import OrderDetailDTO, PushNotificationGateway
from domain.accounts.strikes import apply_no_show_strike
from domain.common.exceptions import (
    DomainException,
    ForbiddenDomainException,
    NotFoundDomainException,
)
from domain.orders.state_machine import validate_order_transition

NO_SHOW_GRACE_MINUTES = 15


@dataclass(frozen=True)
class StudentStrikeProfile:
    id: UUID
    strike_count: int
    suspended_until: datetime | None


@dataclass(frozen=True)
class MarkNoShowResult:
    order_id: UUID
    status: str
    student_id: UUID
    strikes_before: int
    strikes_after: int
    suspended_until_after: datetime | None


class NoShowRepository(Protocol):
    def get_order_for_update(self, order_id: UUID) -> OrderDetailDTO | None: ...

    def get_student_profile_for_update(
        self, student_id: UUID
    ) -> StudentStrikeProfile | None: ...

    def mark_order_no_show(self, order_id: UUID) -> None: ...

    def update_student_strikes(
        self,
        *,
        student_id: UUID,
        strike_count: int,
        suspended_until: datetime | None,
    ) -> None: ...

    def insert_strike_audit(
        self,
        *,
        tenant_id: UUID,
        actor_id: UUID,
        student_id: UUID,
        order_id: UUID,
        strikes_before: int,
        strikes_after: int,
        suspended_until_after: datetime | None,
        created_at: datetime,
    ) -> None: ...

    def create_notification(
        self,
        *,
        user_id: UUID,
        order_id: UUID,
        order_number: int,
        status: str,
        title: str,
        message: str,
    ) -> None: ...


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


class MarkOrderNoShow:
    """
    Transition READY order past 15-minute grace period to NO_SHOW,
    escalate student strikes (+7-day suspension at >= 3), log strike_audit,
    and alert the student.
    """

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        repo: NoShowRepository,
        push_gateway: PushNotificationGateway | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._repo = repo
        self._push_gateway = push_gateway
        self._clock = clock or (lambda: datetime.now(UTC))

    def execute(self, *, actor: AdminActor, order_id: UUID) -> MarkNoShowResult:
        if actor.role != "CANTEEN_ADMIN" or actor.canteen_id is None:
            raise ForbiddenDomainException(
                "Only an assigned CANTEEN_ADMIN can mark orders as no-show."
            )

        now_utc = _ensure_utc(self._clock())

        with self._uow_factory():
            order = self._repo.get_order_for_update(order_id)
            if order is None:
                raise NotFoundDomainException(
                    "Order not found.", code="ORDER_NOT_FOUND"
                )
            if (
                order.tenant_id != actor.tenant_id
                or order.canteen_id != actor.canteen_id
            ):
                raise ForbiddenDomainException(
                    "Cross-canteen no-show action is forbidden."
                )

            validate_order_transition(order.status, "NO_SHOW", actor_scope="ADMIN")

            if order.target_ready_by_time is None:
                raise DomainException(
                    "Order lacks target_ready_by_time to evaluate no-show grace period.",
                    code="GRACE_PERIOD_NOT_ELAPSED",
                    http_status=409,
                )
            grace_deadline = _ensure_utc(order.target_ready_by_time) + timedelta(
                minutes=NO_SHOW_GRACE_MINUTES
            )
            if grace_deadline >= now_utc:
                raise DomainException(
                    "15-minute pickup grace period has not elapsed yet.",
                    code="GRACE_PERIOD_NOT_ELAPSED",
                    http_status=409,
                )

            student = self._repo.get_student_profile_for_update(order.user_id)
            if student is None:
                raise NotFoundDomainException(
                    "Student profile not found.", code="PROFILE_NOT_FOUND"
                )

            strikes_before = student.strike_count
            strikes_after, suspended_until_after = apply_no_show_strike(
                current_strikes=strikes_before,
                current_suspended_until=student.suspended_until,
                now_utc=now_utc,
            )

            self._repo.mark_order_no_show(order.id)
            self._repo.update_student_strikes(
                student_id=student.id,
                strike_count=strikes_after,
                suspended_until=suspended_until_after,
            )
            self._repo.insert_strike_audit(
                tenant_id=order.tenant_id,
                actor_id=actor.user_id,
                student_id=student.id,
                order_id=order.id,
                strikes_before=strikes_before,
                strikes_after=strikes_after,
                suspended_until_after=suspended_until_after,
                created_at=now_utc,
            )

            title = f"Order #{order.order_number} Marked No-Show"
            if suspended_until_after is not None and strikes_after >= 3:
                msg = (
                    f"Order #{order.order_number} was not collected. "
                    f"Strike {strikes_after}/3 recorded; ordering suspended for 7 days."
                )
            else:
                msg = (
                    f"Order #{order.order_number} was not collected. "
                    f"Strike {strikes_after}/3 recorded."
                )
            self._repo.create_notification(
                user_id=student.id,
                order_id=order.id,
                order_number=order.order_number,
                status="NO_SHOW",
                title=title,
                message=msg,
            )

        if self._push_gateway is not None:
            self._push_gateway.send_order_notification(
                user_id=student.id,
                order_id=order.id,
                order_number=order.order_number,
                status="NO_SHOW",
                title=title,
                message=msg,
            )

        return MarkNoShowResult(
            order_id=order.id,
            status="NO_SHOW",
            student_id=student.id,
            strikes_before=strikes_before,
            strikes_after=strikes_after,
            suspended_until_after=suspended_until_after,
        )
