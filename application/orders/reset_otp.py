"""Use case for Canteen Admin reset of locked OTP attempts."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from application.common.uow import UnitOfWork
from application.orders.verify_pickup import (
    HandoverActor,
    HandoverError,
    OrderHandoverRepository,
    assert_order_canteen_access,
    ensure_utc,
)


@dataclass(frozen=True)
class ResetOTPAttemptsCommand:
    order_id: UUID
    actor: HandoverActor


@dataclass(frozen=True)
class ResetOTPAttemptsResult:
    order_id: UUID
    challenge_id: UUID
    status: str
    attempts: int


class ResetOTPAttempts:
    """
    Canteen Admin use case: resets a locked/failed OTP challenge back to
    attempts=0 and status='ACTIVE', logging MANUAL_LOCKOUT_RESET.
    """

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        repo: OrderHandoverRepository,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._repo = repo
        self._clock = clock or (lambda: datetime.now(UTC))

    def execute(self, cmd: ResetOTPAttemptsCommand) -> ResetOTPAttemptsResult:
        if cmd.actor.role != "CANTEEN_ADMIN":
            raise HandoverError(
                "FORBIDDEN_ROLE",
                "Only a CANTEEN_ADMIN can reset OTP lockouts.",
                http_status=403,
            )

        now_utc = ensure_utc(self._clock())

        with self._uow_factory():
            order = self._repo.get_order_for_update(cmd.order_id)
            if order is None:
                raise HandoverError(
                    "ORDER_NOT_FOUND",
                    f"Order {cmd.order_id} was not found.",
                    http_status=404,
                )

            assert_order_canteen_access(order, cmd.actor)

            challenge = self._repo.get_latest_challenge_for_update(order.id)
            if challenge is None:
                raise HandoverError(
                    "OTP_CHALLENGE_NOT_FOUND",
                    "No OTP challenge exists for this order.",
                    http_status=404,
                )

            updated = self._repo.update_challenge_attempts(
                challenge.id,
                attempts=0,
                status="ACTIVE",
            )
            self._repo.log_security_audit(
                order_id=order.id,
                tenant_id=order.tenant_id,
                canteen_id=order.canteen_id,
                actor_id=cmd.actor.user_id,
                action_type="MANUAL_LOCKOUT_RESET",
                attempt_count=0,
                ip_address=cmd.actor.ip_address,
                metadata={
                    "challenge_id": str(challenge.id),
                    "previous_attempts": challenge.attempts,
                    "previous_status": challenge.status,
                },
                created_at=now_utc,
            )

        return ResetOTPAttemptsResult(
            order_id=order.id,
            challenge_id=updated.id,
            status=updated.status,
            attempts=updated.attempts,
        )
