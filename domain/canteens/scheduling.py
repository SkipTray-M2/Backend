"""Smart prep scheduling and live queue engine running in Asia/Kolkata (IST)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
import math
from typing import Any
from zoneinfo import ZoneInfo

from domain.common.exceptions import (
    ServiceClosedException,
    SlotValidationException,
    SundayClosedException,
    ValidationDomainException,
)
from domain.orders.policies import DEFAULT_MAX_ORDER_ITEMS

IST = ZoneInfo("Asia/Kolkata")
VALID_FIXED_DURATIONS: frozenset[int] = frozenset({5, 10, 15, 20, 30})
VALID_SLOT_MODES: frozenset[str] = frozenset({"FIXED", "CUSTOM"})


def parse_hhmm(raw: str, *, field_name: str = "time") -> time:
    """Parse strict HH:MM string into datetime.time."""
    text = (raw or "").strip()
    parts = text.split(":")
    if len(parts) != 2:
        raise ValidationDomainException(f"'{field_name}' must be in HH:MM format.", code="INVALID_TIME_FORMAT")
    try:
        hour = int(parts[0])
        minute = int(parts[1])
        return time(hour=hour, minute=minute)
    except ValueError as exc:
        raise ValidationDomainException(f"'{field_name}' must be a valid HH:MM time.", code="INVALID_TIME_FORMAT") from exc


def _parse_custom_slot(entry: str, fallback_duration: int) -> tuple[str, time, time]:
    text = (entry or "").strip()
    if "-" in text:
        start_raw, end_raw = text.split("-", 1)
        start_t = parse_hhmm(start_raw, field_name="custom_slots")
        end_t = parse_hhmm(end_raw, field_name="custom_slots")
        if end_t <= start_t:
            raise ValidationDomainException(
                f"Custom slot '{text}' must have end time after start time.",
                code="INVALID_CUSTOM_SLOTS",
            )
        return text, start_t, end_t
    start_t = parse_hhmm(text, field_name="custom_slots")
    end_dt = datetime.combine(date(2000, 1, 1), start_t) + timedelta(minutes=fallback_duration)
    return start_t.strftime("%H:%M"), start_t, end_dt.time()


@dataclass(frozen=True)
class LunchSlotConfigEntity:
    """Validated lunch slot and capacity configuration for a canteen."""

    is_lunch_enabled: bool = True
    is_sunday_closed: bool = True
    slot_mode: str = "FIXED"
    service_start_time: str = "11:30"
    service_end_time: str = "15:00"
    slot_duration_minutes: int = 15
    custom_slots: tuple[str, ...] = ()
    disabled_slots: tuple[str, ...] = ()
    slot_capacities: dict[str, int] = field(default_factory=dict)
    default_slot_capacity: int = 20
    max_concurrent_orders: int = 30
    min_notice_minutes: int = 10
    order_cutoff_minutes: int = 5
    kitchen_parallelism: int = 3
    max_items_per_order: int = DEFAULT_MAX_ORDER_ITEMS

    def __post_init__(self) -> None:
        mode = (self.slot_mode or "FIXED").strip().upper()
        if mode not in VALID_SLOT_MODES:
            raise ValidationDomainException("slot_mode must be FIXED or CUSTOM.", code="INVALID_SLOT_MODE")
        object.__setattr__(self, "slot_mode", mode)

        start_t = parse_hhmm(self.service_start_time, field_name="service_start_time")
        end_t = parse_hhmm(self.service_end_time, field_name="service_end_time")
        if start_t >= end_t:
            raise ValidationDomainException(
                "service_start_time must be strictly before service_end_time.",
                code="INVALID_SERVICE_HOURS",
            )
        object.__setattr__(self, "service_start_time", start_t.strftime("%H:%M"))
        object.__setattr__(self, "service_end_time", end_t.strftime("%H:%M"))

        if mode == "FIXED" and self.slot_duration_minutes not in VALID_FIXED_DURATIONS:
            raise ValidationDomainException(
                "slot_duration_minutes must be one of 5, 10, 15, 20, or 30 for FIXED mode.",
                code="INVALID_SLOT_DURATION",
            )

        if self.max_concurrent_orders <= 0:
            raise ValidationDomainException("max_concurrent_orders must be > 0.", code="INVALID_CAPACITY")
        if self.default_slot_capacity <= 0:
            raise ValidationDomainException("default_slot_capacity must be > 0.", code="INVALID_CAPACITY")
        if self.min_notice_minutes < 0:
            raise ValidationDomainException("min_notice_minutes must be >= 0.", code="INVALID_NOTICE_MINUTES")
        if self.order_cutoff_minutes < 0:
            raise ValidationDomainException("order_cutoff_minutes must be >= 0.", code="INVALID_CUTOFF_MINUTES")
        if self.kitchen_parallelism <= 0:
            raise ValidationDomainException("kitchen_parallelism must be > 0.", code="INVALID_PARALLELISM")
        if (
            isinstance(self.max_items_per_order, bool)
            or not isinstance(self.max_items_per_order, int)
            or self.max_items_per_order <= 0
        ):
            raise ValidationDomainException(
                "max_items_per_order must be > 0.",
                code="INVALID_MAX_ITEMS_PER_ORDER",
            )

        if mode == "CUSTOM":
            if not self.custom_slots:
                raise ValidationDomainException(
                    "custom_slots must be non-empty when slot_mode is CUSTOM.",
                    code="INVALID_CUSTOM_SLOTS",
                )
            parsed = [_parse_custom_slot(s, self.slot_duration_minutes) for s in self.custom_slots]
            for idx in range(len(parsed) - 1):
                _, cur_start, cur_end = parsed[idx]
                _, nxt_start, _ = parsed[idx + 1]
                if nxt_start < cur_start:
                    raise ValidationDomainException(
                        "custom_slots must be sorted chronologically.",
                        code="INVALID_CUSTOM_SLOTS",
                    )
                if nxt_start < cur_end:
                    raise ValidationDomainException(
                        "custom_slots must not overlap.",
                        code="INVALID_CUSTOM_SLOTS",
                    )


def compute_prep_minutes(item_prep_times: list[int], total_quantity: int) -> int:
    """Compute clamped prep duration in [8, 35] minutes."""
    base_max = max(item_prep_times) if item_prep_times else 8
    raw = base_max + min(10, max(0, total_quantity - 1))
    return max(8, min(35, raw))


def generate_slots(config: LunchSlotConfigEntity) -> list[tuple[str, time, time]]:
    """Generate ordered (slot_label, start_time, end_time) tuples for a canteen."""
    if config.slot_mode == "CUSTOM":
        return [_parse_custom_slot(entry, config.slot_duration_minutes) for entry in config.custom_slots]

    start_t = parse_hhmm(config.service_start_time)
    end_t = parse_hhmm(config.service_end_time)
    base_date = date(2000, 1, 1)
    cur_dt = datetime.combine(base_date, start_t)
    end_dt = datetime.combine(base_date, end_t)
    step = timedelta(minutes=config.slot_duration_minutes)

    slots: list[tuple[str, time, time]] = []
    while cur_dt + step <= end_dt:
        nxt_dt = cur_dt + step
        slots.append((cur_dt.strftime("%H:%M"), cur_dt.time(), nxt_dt.time()))
        cur_dt = nxt_dt
    return slots


def _evaluate_single_slot(
    *,
    config: LunchSlotConfigEntity,
    slot_label: str,
    slot_start_t: time,
    target_date: date,
    now_ist: datetime,
    prep_minutes: int,
    slot_order_counts: dict[str, int],
    concurrent_active_count: int,
) -> tuple[bool, str | None, int]:
    slot_cap = config.slot_capacities.get(slot_label, config.default_slot_capacity)
    used = slot_order_counts.get(slot_label, 0)
    remaining = max(0, slot_cap - used)

    if slot_label in config.disabled_slots:
        return False, "SLOT_DISABLED", remaining

    slot_start_dt = datetime.combine(target_date, slot_start_t, tzinfo=IST)
    if slot_start_dt < now_ist:
        return False, "PAST_TIME", remaining

    lead_minutes = max(config.min_notice_minutes, prep_minutes)
    earliest_ready = now_ist + timedelta(minutes=lead_minutes)
    cutoff_dt = slot_start_dt - timedelta(minutes=config.order_cutoff_minutes)
    if now_ist > cutoff_dt or slot_start_dt < earliest_ready:
        return False, "INSUFFICIENT_LEAD_TIME", remaining

    if used >= slot_cap or concurrent_active_count >= config.max_concurrent_orders:
        return False, "CAPACITY_EXCEEDED", 0

    return True, None, remaining


def find_next_feasible_slot(
    *,
    config: LunchSlotConfigEntity,
    target_date: date,
    now_ist: datetime,
    prep_minutes: int,
    slot_order_counts: dict[str, int],
    concurrent_active_count: int,
) -> str | None:
    """Return the earliest feasible slot label for target_date, or None if none available."""
    if not config.is_lunch_enabled:
        return None
    if config.is_sunday_closed and target_date.weekday() == 6:
        return None

    for label, start_t, _ in generate_slots(config):
        ok, _, _ = _evaluate_single_slot(
            config=config,
            slot_label=label,
            slot_start_t=start_t,
            target_date=target_date,
            now_ist=now_ist,
            prep_minutes=prep_minutes,
            slot_order_counts=slot_order_counts,
            concurrent_active_count=concurrent_active_count,
        )
        if ok:
            return label
    return None


def list_slot_availability(
    *,
    config: LunchSlotConfigEntity,
    target_date: date,
    now_ist: datetime,
    prep_minutes: int,
    slot_order_counts: dict[str, int],
    concurrent_active_count: int,
) -> dict[str, Any]:
    """Return full slot availability list and next_feasible_slot for GET /canteens/{id}/slots."""
    if not config.is_lunch_enabled:
        return {
            "date": target_date.isoformat(),
            "is_service_open": False,
            "closed_reason": "SERVICE_CLOSED",
            "prep_minutes": prep_minutes,
            "next_feasible_slot": None,
            "slots": [],
        }
    if config.is_sunday_closed and target_date.weekday() == 6:
        return {
            "date": target_date.isoformat(),
            "is_service_open": False,
            "closed_reason": "SUNDAY_CLOSED",
            "prep_minutes": prep_minutes,
            "next_feasible_slot": None,
            "slots": [],
        }

    slots_out: list[dict[str, Any]] = []
    next_feasible: str | None = None
    for label, start_t, end_t in generate_slots(config):
        ok, reason, remaining = _evaluate_single_slot(
            config=config,
            slot_label=label,
            slot_start_t=start_t,
            target_date=target_date,
            now_ist=now_ist,
            prep_minutes=prep_minutes,
            slot_order_counts=slot_order_counts,
            concurrent_active_count=concurrent_active_count,
        )
        if ok and next_feasible is None:
            next_feasible = label
        slots_out.append(
            {
                "slot_label": label,
                "start_time": start_t.strftime("%H:%M"),
                "end_time": end_t.strftime("%H:%M"),
                "available": ok,
                "remaining_capacity": remaining,
                "reason": reason,
            }
        )

    return {
        "date": target_date.isoformat(),
        "is_service_open": True,
        "closed_reason": None,
        "prep_minutes": prep_minutes,
        "next_feasible_slot": next_feasible,
        "slots": slots_out,
    }


def calculate_order_schedule(
    *,
    config: LunchSlotConfigEntity,
    requested_slot_label: str,
    target_date: date,
    now_ist: datetime,
    item_prep_times: list[int],
    total_quantity: int,
    slot_order_counts: dict[str, int],
    concurrent_active_count: int,
) -> tuple[datetime, int]:
    """Validate requested slot in strict 8-step order and return (target_ready_by_utc, prep_minutes)."""
    if not config.is_lunch_enabled:
        raise ServiceClosedException()
    if config.is_sunday_closed and target_date.weekday() == 6:
        raise SundayClosedException()

    slots = generate_slots(config)
    matched = next((s for s in slots if s[0] == requested_slot_label), None)
    prep_minutes = compute_prep_minutes(item_prep_times, total_quantity)
    next_feasible = find_next_feasible_slot(
        config=config,
        target_date=target_date,
        now_ist=now_ist,
        prep_minutes=prep_minutes,
        slot_order_counts=slot_order_counts,
        concurrent_active_count=concurrent_active_count,
    )

    if matched is None:
        raise SlotValidationException(
            f"Requested pickup slot '{requested_slot_label}' does not exist in canteen schedule.",
            code="INVALID_SLOT",
            http_status=400,
            next_feasible_slot=next_feasible,
        )

    slot_label, slot_start_t, _ = matched
    ok, reason, _ = _evaluate_single_slot(
        config=config,
        slot_label=slot_label,
        slot_start_t=slot_start_t,
        target_date=target_date,
        now_ist=now_ist,
        prep_minutes=prep_minutes,
        slot_order_counts=slot_order_counts,
        concurrent_active_count=concurrent_active_count,
    )
    if not ok:
        http_status = 409 if reason == "CAPACITY_EXCEEDED" else 400
        raise SlotValidationException(
            f"Requested pickup slot '{slot_label}' is unavailable ({reason}).",
            code=reason or "SLOT_UNAVAILABLE",
            http_status=http_status,
            next_feasible_slot=next_feasible,
        )

    target_ready_ist = datetime.combine(target_date, slot_start_t, tzinfo=IST)
    return target_ready_ist.astimezone(ZoneInfo("UTC")), prep_minutes


def compute_live_queue_metrics(
    *,
    active_orders: list[dict[str, Any]],
    kitchen_parallelism: int,
    now_ist: datetime,
) -> dict[str, int]:
    """Compute active_orders count, estimated_wait_minutes, and delay_minutes."""
    total_remaining = 0
    max_delay = 0
    in_kitchen_count = 0

    for order in active_orders:
        status = order.get("status")
        if status in {"ACCEPTED", "PREPARING"}:
            in_kitchen_count += 1
            prep = int(order.get("prep_time_minutes") or 10)
            accepted_at = order.get("accepted_at") or order.get("created_at")
            elapsed = 0
            if isinstance(accepted_at, datetime):
                acc_ist = accepted_at.astimezone(IST) if accepted_at.tzinfo else accepted_at.replace(tzinfo=IST)
                elapsed = max(0, int((now_ist - acc_ist).total_seconds() // 60))
            total_remaining += max(1, prep - elapsed)

        target_ready = order.get("target_ready_by_time")
        if isinstance(target_ready, datetime) and status in {"PLACED", "ACCEPTED", "PREPARING"}:
            ready_ist = target_ready.astimezone(IST) if target_ready.tzinfo else target_ready.replace(tzinfo=IST)
            delay = max(0, int((now_ist - ready_ist).total_seconds() // 60))
            if delay > max_delay:
                max_delay = delay

    parallelism = max(1, kitchen_parallelism)
    estimated_wait = math.ceil(total_remaining / parallelism) if total_remaining > 0 else 0
    return {
        "active_orders": len(active_orders),
        "in_kitchen_orders": in_kitchen_count,
        "estimated_wait_minutes": estimated_wait,
        "delay_minutes": max_delay,
    }
