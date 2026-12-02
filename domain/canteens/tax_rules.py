"""Pure domain validation rules for canteen lunch schedules and GST tax configs."""

from __future__ import annotations

from datetime import time
from decimal import Decimal, InvalidOperation
import re

from domain.common.exceptions import ValidationDomainException

VALID_SLOT_MODES = {"FIXED", "CUSTOM"}
_GSTIN_REGEX = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z]{1}[1-9A-Z]{1}Z[0-9A-Z]{1}$")


def validate_tax_config(
    *,
    gst_rate_percent: Decimal | str | int | float,
    gstin: str = "",
    is_tax_inclusive: bool = True,
) -> dict:
    """Validate canteen GST configuration (0 <= gst_rate_percent <= 28)."""
    try:
        dec_gst = Decimal(str(gst_rate_percent)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValidationDomainException("Invalid GST rate.", code="INVALID_GST_RATE") from exc

    if dec_gst < Decimal("0.00") or dec_gst > Decimal("28.00"):
        raise ValidationDomainException(
            "gst_rate_percent must be between 0 and 28.",
            code="INVALID_GST_RATE",
        )

    cleaned_gstin = (gstin or "").strip().upper()
    if cleaned_gstin and not _GSTIN_REGEX.fullmatch(cleaned_gstin):
        raise ValidationDomainException("Invalid GSTIN format.", code="INVALID_GSTIN")

    return {
        "gst_rate_percent": dec_gst,
        "gstin": cleaned_gstin,
        "is_tax_inclusive": bool(is_tax_inclusive),
    }


def _parse_hhmm(value: str) -> time:
    try:
        parts = str(value).strip().split(":")
        return time(int(parts[0]), int(parts[1]))
    except (ValueError, IndexError, TypeError) as exc:
        raise ValidationDomainException(
            "Time values must be formatted as HH:MM.",
            code="INVALID_TIME_FORMAT",
        ) from exc


def validate_lunch_schedule(*, slot_mode: str, slots: list[dict]) -> dict:
    """Validate lunch_slot_configs in Asia/Kolkata bounds."""
    normalized_mode = (slot_mode or "").strip().upper()
    if normalized_mode not in VALID_SLOT_MODES:
        raise ValidationDomainException(
            "slot_mode must be FIXED or CUSTOM.",
            code="INVALID_SLOT_MODE",
        )
    if not isinstance(slots, list) or not slots:
        raise ValidationDomainException(
            "At least one lunch slot must be provided.",
            code="INVALID_SLOTS",
        )

    normalized_slots = []
    for slot in slots:
        if not isinstance(slot, dict):
            raise ValidationDomainException("Each slot must be an object.", code="INVALID_SLOTS")
        label = str(slot.get("label", "")).strip()
        if not label or len(label) > 40:
            raise ValidationDomainException(
                "Slot label must be between 1 and 40 characters.",
                code="INVALID_SLOTS",
            )
        start_t = _parse_hhmm(slot.get("start_time", ""))
        end_t = _parse_hhmm(slot.get("end_time", ""))
        cutoff_t = _parse_hhmm(slot.get("cutoff_time", slot.get("start_time", "")))
        if start_t >= end_t:
            raise ValidationDomainException(
                f"Slot '{label}' start_time must be before end_time.",
                code="INVALID_SLOT_BOUNDS",
            )
        if cutoff_t > end_t:
            raise ValidationDomainException(
                f"Slot '{label}' cutoff_time cannot be after end_time.",
                code="INVALID_SLOT_BOUNDS",
            )
        try:
            max_capacity = int(slot.get("max_capacity", 50))
        except (TypeError, ValueError) as exc:
            raise ValidationDomainException("Invalid max_capacity.", code="INVALID_SLOTS") from exc
        if max_capacity < 1:
            raise ValidationDomainException(
                "max_capacity must be at least 1.",
                code="INVALID_SLOTS",
            )

        normalized_slots.append(
            {
                "label": label,
                "start_time": start_t.strftime("%H:%M"),
                "end_time": end_t.strftime("%H:%M"),
                "cutoff_time": cutoff_t.strftime("%H:%M"),
                "max_capacity": max_capacity,
            }
        )

    return {
        "slot_mode": normalized_mode,
        "timezone": "Asia/Kolkata",
        "slots": normalized_slots,
    }
