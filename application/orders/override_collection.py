"""Use case for audited manual collection override at the pickup counter."""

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
class ManualCollectionOverrideCommand:
    order_id: UUID
    reason: str
    actor: HandoverActor


@dataclass(frozen=True)
class ManualCollectionOverrideResult:
    order_id: UUID
    status: str
    collected_at: datetime
    reason: str


class ManualCollectionOverride:
    """
    Manually marks a READY order as COLLECTED with an audited override reason
    (minimum 5 non-whitespace characters).
    """

    MIN_REASON_LENGTH = 5

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        repo: OrderHandoverRepository,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._repo = repo
        self._clock = clock or (lambda: datetime.now(UTC))

    def execute(
        self, cmd: ManualCollectionOverrideCommand
    ) -> ManualCollectionOverrideResult:
        normalized_reason = (cmd.reason or "").strip()
        if len(normalized_reason) < self.MIN_REASON_LENGTH:
            raise HandoverError(
                "INVALID_OVERRIDE_REASON",
                f"Override reason must be at least {self.MIN_REASON_LENGTH} characters.",
                http_status=400,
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

            if order.status != "READY":
                raise HandoverError(
                    "INVALID_ORDER_STATUS",
                    f"Only READY orders can be manually overridden (current: {order.status}).",
                    http_status=409,
                )

            updated = self._repo.mark_order_collected(
                order.id,
                collected_at=now_utc,
                otp_used_at=None,
            )
            self._repo.insert_collection_override(
                order_id=order.id,
                tenant_id=order.tenant_id,
                canteen_id=order.canteen_id,
                actor_id=cmd.actor.user_id,
                reason=normalized_reason,
                created_at=now_utc,
            )
            self._repo.log_security_audit(
                order_id=order.id,
                tenant_id=order.tenant_id,
                canteen_id=order.canteen_id,
                actor_id=cmd.actor.user_id,
                action_type="COLLECTION_OVERRIDE",
                attempt_count=0,
                ip_address=cmd.actor.ip_address,
                metadata={"reason": normalized_reason},
                created_at=now_utc,
            )

        return ManualCollectionOverrideResult(
            order_id=updated.id,
            status=updated.status,
            collected_at=now_utc,
            reason=normalized_reason,
        )
