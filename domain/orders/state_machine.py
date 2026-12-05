"""Order status state machine, consumer cancel guard, and no-show grace period check."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

from domain.common.exceptions import (
    InvalidOrderTransitionException,
    OrderAlreadyAcceptedException,
    ValidationDomainException,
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

ADMIN_TRANSITION_TARGETS: frozenset[str] = frozenset(
    {"ACCEPTED", "REJECTED", "PREPARING", "READY"}
)

HISTORY_ORDER_STATUSES: tuple[str, ...] = ("COLLECTED", "CANCELLED", "NO_SHOW")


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


def validate_admin_status_transition(current_status: str, target_status: str) -> None:
    """Validate a canteen-admin order transition against permitted admin target statuses."""
    if target_status not in ADMIN_TRANSITION_TARGETS:
        raise InvalidOrderTransitionException(current_status, target_status)
    validate_order_transition(current_status, target_status)


def validate_batch_prepare_inputs(order_ids: Sequence[Any]) -> None:
    """Ensure batch preparation receives a non-empty, duplicate-free collection of order IDs."""
    if not order_ids:
        raise ValidationDomainException(
            "At least one order_id is required for batch preparation.",
            code="EMPTY_BATCH",
        )
    if len(set(order_ids)) != len(order_ids):
        raise ValidationDomainException(
            "Duplicate order_ids are not allowed in batch preparation.",
            code="DUPLICATE_ORDER_IDS",
        )


def validate_delay_broadcast(delay_minutes: int, reason: str) -> str:
    """Validate prep delay broadcast bounds (1-120 mins) and non-whitespace reason (>= 3 chars)."""
    if isinstance(delay_minutes, bool) or not isinstance(delay_minutes, int) or not (1 <= delay_minutes <= 120):
        raise ValidationDomainException(
            "delay_minutes must be an integer between 1 and 120.",
            code="INVALID_DELAY_MINUTES",
        )
    cleaned_reason = (reason or "").strip()
    if len(cleaned_reason) < 3:
        raise ValidationDomainException(
            "Delay reason must contain at least 3 non-whitespace characters.",
            code="INVALID_DELAY_REASON",
        )
    return cleaned_reason
