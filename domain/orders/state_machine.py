"""Order status state machine, consumer cancel guard, and no-show grace period check."""

from __future__ import annotations

from datetime import datetime, timedelta

from domain.common.exceptions import (
    InvalidOrderTransitionException,
    OrderAlreadyAcceptedException,
)

VALID_ORDER_TRANSITIONS: dict[str, frozenset[str]] = {
    "PLACED": frozenset({"ACCEPTED", "REJECTED", "CANCELLED"}),
    "ACCEPTED": frozenset({"PREPARING"}),
    "PREPARING": frozenset({"READY"}),
    "READY": frozenset({"COLLECTED", "NO_SHOW"}),
    "REJECTED": frozenset(),
    "CANCELLED": frozenset(),
    "COLLECTED": frozenset(),
    "NO_SHOW": frozenset(),
}

NO_SHOW_GRACE_MINUTES = 15


def validate_order_transition(current_status: str, target_status: str) -> None:
    """Validate an order status transition against the SkipTray v2 state machine."""
    allowed = VALID_ORDER_TRANSITIONS.get(current_status, frozenset())
    if target_status not in allowed:
        raise InvalidOrderTransitionException(current_status, target_status)


def ensure_consumer_can_cancel(current_status: str) -> None:
    """Consumer may cancel only while order is still in PLACED status."""
    if current_status != "PLACED":
        raise OrderAlreadyAcceptedException(current_status)


def ensure_no_show_eligible(
    *,
    current_status: str,
    target_ready_by_time: datetime,
    now_utc: datetime,
) -> None:
    """Verify order is READY and 15-minute grace period after target_ready_by_time has elapsed."""
    validate_order_transition(current_status, "NO_SHOW")
    grace_deadline = target_ready_by_time + timedelta(minutes=NO_SHOW_GRACE_MINUTES)
    if grace_deadline >= now_utc:
        raise InvalidOrderTransitionException(
            current_status,
            "NO_SHOW (15-minute grace period has not elapsed)",
        )
