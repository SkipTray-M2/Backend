"""Consumer strike and suspension policy (pure stdlib + domain.common)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from domain.common.exceptions import DomainException

STRIKE_SUSPENSION_THRESHOLD = 3
STRIKE_SUSPENSION_DAYS = 7


class UserSuspendedException(DomainException):
    def __init__(self, strike_count: int, suspended_until: datetime) -> None:
        super().__init__(
            "Account is temporarily suspended due to repeated no-shows.",
            code="USER_SUSPENDED",
            http_status=403,
            extra={
                "strike_count": strike_count,
                "suspended_until": suspended_until.isoformat(),
            },
        )


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def ensure_user_not_suspended(
    *,
    strike_count: int,
    suspended_until: datetime | None,
    now_utc: datetime,
) -> None:
    """Raise UserSuspendedException if the consumer is under an active suspension."""
    if suspended_until is not None and _as_utc(suspended_until) > _as_utc(now_utc):
        raise UserSuspendedException(strike_count, _as_utc(suspended_until))


def apply_no_show_strike(
    *,
    current_strikes: int,
    current_suspended_until: datetime | None,
    now_utc: datetime,
) -> tuple[int, datetime | None]:
    """Increment strikes and apply a 7-day suspension once strike_count >= 3."""
    new_strikes = current_strikes + 1
    new_suspended_until = current_suspended_until
    if new_strikes >= STRIKE_SUSPENSION_THRESHOLD:
        new_suspended_until = _as_utc(now_utc) + timedelta(days=STRIKE_SUSPENSION_DAYS)
    return new_strikes, new_suspended_until
