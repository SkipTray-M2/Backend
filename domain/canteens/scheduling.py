"""Smart Prep Scheduling & Live Queue Engine (pure Python stdlib + domain.common)."""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from domain.common.exceptions import DomainException, ValidationDomainException

IST_TZ = ZoneInfo("Asia/Kolkata")
VALID_FIXED_DURATIONS = frozenset({5, 10, 15, 20, 30})
MIN_PREP_MINUTES = 8
MAX_PREP_MINUTES = 35
DEFAULT_KITCHEN_PARALLELISM = 3


class ServiceClosedException(DomainException):
    def __init__(
        self, message: str = "Canteen lunch ordering is currently disabled."
    ) -> None:
        super().__init__(message, code="SERVICE_CLOSED", http_status=409)


class SundayClosedException(DomainException):
    def __init__(self, message: str = "Canteen is closed on Sundays.") -> None:
        super().__init__(message, code="SUNDAY_CLOSED", http_status=409)


class SlotValidationException(DomainException):
    def __init__(
        self,
        message: str,
        *,
        code: str,
        http_status: int = 409,
        next_feasible_slot: str | None = None,
    ) -> None:
        extra: dict[str, Any] = {"next_feasible_slot": next_feasible_slot}
        super().__init__(message, code=code, http_status=http_status, extra=extra)


@dataclass(frozen=True)
class LunchSlotConfigData:
    service_start_time: str = "12:00"
    service_end_time: str = "14:00"
    slot_duration_minutes: int = 15
    min_notice_minutes: int = 30
    is_lunch_enabled: bool = True
    is_sunday_closed: bool = True
    disabled_slots: tuple[str, ...] = ()
    slot_capacities: dict[str, int] | None = None
    custom_slots: tuple[Any, ...] = ()
    default_prep_time_minutes: int = 10
    max_concurrent_orders: int = 15
    order_cutoff_minutes: int = 15
    slot_mode: str = "FIXED"


@dataclass(frozen=True)
class GeneratedSlot:
    label: str
    start_ist: datetime
    end_ist: datetime
    capacity: int


@dataclass(frozen=True)
class SlotAvailability:
    label: str
    start_time: str
    end_time: str
    is_available: bool
    reason_code: str | None
    remaining_capacity: int


@dataclass(frozen=True)
class ScheduleValidationResult:
    slot_label: str
    requested_pickup_time: datetime
    estimated_prep_duration_minutes: int
    planned_prep_start_time: datetime
    target_ready_by_time: datetime


@dataclass(frozen=True)
class ActiveQueueOrder:
    status: str
    estimated_prep_duration_minutes: int
    preparation_started_at: datetime | None
    target_ready_by_time: datetime | None
    pickup_time: str | None = None


@dataclass(frozen=True)
class QueueStatusResult:
    active_orders: int
    estimated_wait_minutes: int
    delay_minutes: int


def to_ist(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=IST_TZ)
    return dt.astimezone(IST_TZ)


def parse_hhmm(raw: str) -> time:
    cleaned = (raw or "").strip()
    parts = cleaned.split(":")
    if len(parts) != 2:
        raise ValidationDomainException(
            f"Invalid HH:MM time value '{raw}'.",
            code="INVALID_TIME_FORMAT",
        )
    try:
        hour = int(parts[0])
        minute = int(parts[1])
        return time(hour=hour, minute=minute)
    except ValueError as exc:
        raise ValidationDomainException(
            f"Invalid HH:MM time value '{raw}'.",
            code="INVALID_TIME_FORMAT",
        ) from exc


def compute_prep_minutes(
    item_prep_times: list[int] | tuple[int, ...],
    total_quantity: int,
    *,
    default_prep_minutes: int = 10,
) -> int:
    """
    clamp(max(prep_time_minutes_i) + min(10, total_quantity - 1), 8, 35)
    """
    if not item_prep_times:
        raw = default_prep_minutes
    else:
        max_item_prep = max(item_prep_times)
        qty_penalty = min(10, max(0, total_quantity - 1))
        raw = max_item_prep + qty_penalty
    return max(MIN_PREP_MINUTES, min(MAX_PREP_MINUTES, raw))


def _resolve_slot_capacity(
    config: LunchSlotConfigData,
    label: str,
) -> int:
    caps = config.slot_capacities or {}
    if label in caps:
        return max(0, int(caps[label]))
    return max(1, int(config.max_concurrent_orders))


def generate_slots_for_date(
    config: LunchSlotConfigData,
    target_date: date,
) -> list[GeneratedSlot]:
    """Generate FIXED or CUSTOM slots in Asia/Kolkata for `target_date`."""
    mode = (config.slot_mode or "FIXED").upper()
    if mode == "CUSTOM":
        return _generate_custom_slots(config, target_date)

    duration = int(config.slot_duration_minutes)
    if duration not in VALID_FIXED_DURATIONS:
        raise ValidationDomainException(
            f"slot_duration_minutes must be one of {sorted(VALID_FIXED_DURATIONS)}.",
            code="INVALID_SLOT_DURATION",
        )

    start_t = parse_hhmm(config.service_start_time)
    end_t = parse_hhmm(config.service_end_time)
    start_dt = datetime.combine(target_date, start_t, tzinfo=IST_TZ)
    end_dt = datetime.combine(target_date, end_t, tzinfo=IST_TZ)
    if start_dt >= end_dt:
        raise ValidationDomainException(
            "service_start_time must be earlier than service_end_time.",
            code="INVALID_SERVICE_HOURS",
        )

    slots: list[GeneratedSlot] = []
    step = timedelta(minutes=duration)
    cursor = start_dt
    while cursor + step <= end_dt:
        label = cursor.strftime("%H:%M")
        slots.append(
            GeneratedSlot(
                label=label,
                start_ist=cursor,
                end_ist=cursor + step,
                capacity=_resolve_slot_capacity(config, label),
            )
        )
        cursor += step
    return slots


def _generate_custom_slots(
    config: LunchSlotConfigData,
    target_date: date,
) -> list[GeneratedSlot]:
    if not config.custom_slots:
        raise ValidationDomainException(
            "custom_slots cannot be empty when slot_mode is CUSTOM.",
            code="EMPTY_CUSTOM_SLOTS",
        )

    duration = max(5, int(config.slot_duration_minutes or 15))
    parsed_slots: list[GeneratedSlot] = []

    for entry in config.custom_slots:
        if isinstance(entry, dict):
            raw_start = str(
                entry.get("start_time")
                or entry.get("start")
                or entry.get("label")
                or ""
            )
            raw_end = entry.get("end_time") or entry.get("end")
            label = str(entry.get("label") or raw_start).strip()
            start_dt = datetime.combine(
                target_date, parse_hhmm(raw_start), tzinfo=IST_TZ
            )
            end_dt = (
                datetime.combine(target_date, parse_hhmm(str(raw_end)), tzinfo=IST_TZ)
                if raw_end
                else start_dt + timedelta(minutes=duration)
            )
        else:
            raw_str = str(entry).strip()
            if "-" in raw_str:
                left, right = raw_str.split("-", 1)
                start_dt = datetime.combine(
                    target_date, parse_hhmm(left), tzinfo=IST_TZ
                )
                end_dt = datetime.combine(target_date, parse_hhmm(right), tzinfo=IST_TZ)
                label = raw_str
            else:
                start_dt = datetime.combine(
                    target_date, parse_hhmm(raw_str), tzinfo=IST_TZ
                )
                end_dt = start_dt + timedelta(minutes=duration)
                label = start_dt.strftime("%H:%M")

        if start_dt >= end_dt:
            raise ValidationDomainException(
                f"Custom slot '{label}' must have start earlier than end.",
                code="INVALID_CUSTOM_SLOT",
            )
        parsed_slots.append(
            GeneratedSlot(
                label=label,
                start_ist=start_dt,
                end_ist=end_dt,
                capacity=_resolve_slot_capacity(config, label),
            )
        )

    parsed_slots.sort(key=lambda s: s.start_ist)
    for prev, curr in itertools.pairwise(parsed_slots):
        if curr.start_ist < prev.end_ist:
            raise ValidationDomainException(
                "custom_slots must not overlap.",
                code="OVERLAPPING_CUSTOM_SLOTS",
            )
    return parsed_slots


def _check_slot_reason(
    slot: GeneratedSlot,
    *,
    config: LunchSlotConfigData,
    now_ist: datetime,
    prep_minutes: int,
    slot_order_counts: dict[str, int],
    overlapping_active_count: int,
) -> str | None:
    disabled = {s.strip() for s in config.disabled_slots}
    if slot.label in disabled:
        return "SLOT_DISABLED"

    if slot.start_ist < now_ist:
        return "PAST_TIME"

    lead_minutes = max(int(config.min_notice_minutes), prep_minutes)
    earliest_ready = now_ist + timedelta(minutes=lead_minutes)
    cutoff_deadline = slot.start_ist - timedelta(
        minutes=int(config.order_cutoff_minutes)
    )
    if earliest_ready > slot.start_ist or now_ist > cutoff_deadline:
        return "INSUFFICIENT_LEAD_TIME"

    used = slot_order_counts.get(slot.label, 0)
    if used >= slot.capacity or overlapping_active_count >= int(
        config.max_concurrent_orders
    ):
        return "CAPACITY_EXCEEDED"

    return None


def evaluate_slots_for_date(
    config: LunchSlotConfigData,
    *,
    target_date: date,
    now_utc: datetime,
    prep_minutes: int,
    slot_order_counts: dict[str, int] | None = None,
    overlapping_counts_by_slot: dict[str, int] | None = None,
    global_active_orders: int = 0,
) -> tuple[list[SlotAvailability], str | None]:
    """Evaluate all slots for `target_date` and return (availability_list, next_feasible_slot)."""
    if not config.is_lunch_enabled:
        raise ServiceClosedException()
    if config.is_sunday_closed and target_date.weekday() == 6:
        raise SundayClosedException()

    now_ist = to_ist(now_utc)
    counts = slot_order_counts or {}
    overlap_map = overlapping_counts_by_slot or {}
    generated = generate_slots_for_date(config, target_date)

    availabilities: list[SlotAvailability] = []
    next_feasible: str | None = None

    for slot in generated:
        overlap = overlap_map.get(slot.label, global_active_orders)
        reason = _check_slot_reason(
            slot,
            config=config,
            now_ist=now_ist,
            prep_minutes=prep_minutes,
            slot_order_counts=counts,
            overlapping_active_count=overlap,
        )
        used = counts.get(slot.label, 0)
        remaining = max(0, slot.capacity - used)
        is_avail = reason is None
        if is_avail and next_feasible is None:
            next_feasible = slot.label

        availabilities.append(
            SlotAvailability(
                label=slot.label,
                start_time=slot.start_ist.strftime("%H:%M"),
                end_time=slot.end_ist.strftime("%H:%M"),
                is_available=is_avail,
                reason_code=reason,
                remaining_capacity=remaining,
            )
        )

    return availabilities, next_feasible


def validate_requested_slot(
    config: LunchSlotConfigData,
    *,
    target_date: date,
    slot_label: str,
    now_utc: datetime,
    prep_minutes: int,
    slot_order_counts: dict[str, int] | None = None,
    overlapping_counts_by_slot: dict[str, int] | None = None,
    global_active_orders: int = 0,
) -> ScheduleValidationResult:
    """
    Validate a requested pickup slot against PRD 1B Section 2.1 rules in order.
    Raises structured DomainException with `next_feasible_slot` on failure.
    """
    availabilities, next_feasible = evaluate_slots_for_date(
        config,
        target_date=target_date,
        now_utc=now_utc,
        prep_minutes=prep_minutes,
        slot_order_counts=slot_order_counts,
        overlapping_counts_by_slot=overlapping_counts_by_slot,
        global_active_orders=global_active_orders,
    )

    generated = {s.label: s for s in generate_slots_for_date(config, target_date)}
    normalized_label = (slot_label or "").strip()
    if normalized_label not in generated:
        raise SlotValidationException(
            f"Requested pickup slot '{slot_label}' does not exist for this canteen.",
            code="INVALID_SLOT",
            http_status=400,
            next_feasible_slot=next_feasible,
        )

    matched_avail = next(a for a in availabilities if a.label == normalized_label)
    if not matched_avail.is_available:
        reason = matched_avail.reason_code or "SLOT_UNAVAILABLE"
        http_status = 409 if reason == "CAPACITY_EXCEEDED" else 400
        raise SlotValidationException(
            f"Requested pickup slot '{normalized_label}' is unavailable ({reason}).",
            code=reason,
            http_status=http_status,
            next_feasible_slot=next_feasible,
        )

    slot = generated[normalized_label]
    target_ready = slot.start_ist
    planned_prep_start = target_ready - timedelta(minutes=prep_minutes)
    return ScheduleValidationResult(
        slot_label=slot.label,
        requested_pickup_time=slot.start_ist,
        estimated_prep_duration_minutes=prep_minutes,
        planned_prep_start_time=planned_prep_start,
        target_ready_by_time=target_ready,
    )


def calculate_live_queue_status(
    active_orders: list[ActiveQueueOrder],
    *,
    now_utc: datetime,
    kitchen_parallelism: int = DEFAULT_KITCHEN_PARALLELISM,
) -> QueueStatusResult:
    """
    Compute live queue metrics per PRD 1B Section 2.1:
      estimated_wait_minutes = ceil(sum(remaining_prep(o)) / kitchen_parallelism)
      delay_minutes = max(0, now_ist - target_ready_by_time)
    """
    now_ist = to_ist(now_utc)
    parallelism = max(1, int(kitchen_parallelism))

    total_remaining_prep = 0.0
    max_delay_minutes = 0
    in_kitchen_count = 0

    for order in active_orders:
        if order.status in {"ACCEPTED", "PREPARING"}:
            in_kitchen_count += 1
            est_prep = max(1, int(order.estimated_prep_duration_minutes or 10))
            if order.preparation_started_at is not None:
                elapsed = max(
                    0.0,
                    (now_ist - to_ist(order.preparation_started_at)).total_seconds()
                    / 60.0,
                )
                remaining = max(0.0, est_prep - elapsed)
            else:
                remaining = float(est_prep)
            total_remaining_prep += remaining

        if (
            order.status in {"ACCEPTED", "PREPARING", "READY"}
            and order.target_ready_by_time
        ):
            delay = int(
                (now_ist - to_ist(order.target_ready_by_time)).total_seconds() // 60
            )
            max_delay_minutes = max(max_delay_minutes, delay)

    est_wait = (
        math.ceil(total_remaining_prep / parallelism) if total_remaining_prep > 0 else 0
    )
    return QueueStatusResult(
        active_orders=in_kitchen_count,
        estimated_wait_minutes=est_wait,
        delay_minutes=max(0, max_delay_minutes),
    )


def validate_schedule_config(config: LunchSlotConfigData) -> None:
    """Validate PRD 3B canteen lunch schedule invariants."""
    mode = (config.slot_mode or "FIXED").strip().upper()
    if mode not in {"FIXED", "CUSTOM"}:
        raise ValidationDomainException(
            "slot_mode must be FIXED or CUSTOM.",
            code="INVALID_SLOT_MODE",
        )
    if int(config.max_concurrent_orders) <= 0:
        raise ValidationDomainException(
            "max_concurrent_orders must be greater than 0.",
            code="INVALID_MAX_CONCURRENT_ORDERS",
        )
    if int(config.order_cutoff_minutes) < 0:
        raise ValidationDomainException(
            "order_cutoff_minutes must be >= 0.",
            code="INVALID_ORDER_CUTOFF",
        )
    if int(config.min_notice_minutes) < 0:
        raise ValidationDomainException(
            "min_notice_minutes must be >= 0.",
            code="INVALID_MIN_NOTICE",
        )
    generate_slots_for_date(config, date(2026, 1, 5))
