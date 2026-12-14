"""Use case for Canteen Admin daily & date-range settlement summary (Task 39)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Protocol
from uuid import UUID

from domain.common.exceptions import ForbiddenDomainException, ValidationDomainException
from domain.payments.settlement_summary import (
    COMMISSION_ROUNDING_RANGE,
    DEFAULT_COMMISSION_ROUNDING_POLICY,
    PLATFORM_COMMISSION_PERCENT,
    DailySettlementBreakdown,
    build_daily_breakdown,
    compute_platform_commission_paise,
    validate_commission_rounding_policy,
)

IST = timezone(timedelta(hours=5, minutes=30))
MAX_SUMMARY_RANGE_DAYS = 366


@dataclass(frozen=True)
class SettlementTransactionRow:
    """Minimal read-only projection of a payment record within a date range."""

    status: str
    amount_paise: int
    occurred_at: datetime


class CanteenSettlementReadRepository(Protocol):
    """Port for reading canteen-scoped PAID and REFUNDED payment records."""

    def list_settlement_transactions(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        start_utc: datetime,
        end_exclusive_utc: datetime,
    ) -> list[SettlementTransactionRow]: ...


def _parse_iso_date(raw_value: str | None, field_name: str) -> date:
    if raw_value is None or not str(raw_value).strip():
        raise ValidationDomainException(
            f"Query parameter '{field_name}' is required (YYYY-MM-DD).",
            code="MISSING_DATE_PARAMETER",
        )
    cleaned = str(raw_value).strip()
    try:
        return date.fromisoformat(cleaned)
    except ValueError as exc:
        raise ValidationDomainException(
            f"Query parameter '{field_name}' must be a valid YYYY-MM-DD date.",
            code="INVALID_DATE_FORMAT",
        ) from exc


class GetCanteenSettlementSummaryUseCase:
    """Compute integer-paise daily & date-range settlement summary for a canteen admin."""

    def __init__(self, settlement_repo: CanteenSettlementReadRepository) -> None:
        self._settlement_repo = settlement_repo

    def execute(
        self,
        *,
        tenant_id: UUID,
        actor_canteen_id: UUID | None,
        start_date_raw: str | None,
        end_date_raw: str | None,
        commission_rounding_policy: str | None = DEFAULT_COMMISSION_ROUNDING_POLICY,
    ) -> dict[str, Any]:
        if actor_canteen_id is None:
            raise ForbiddenDomainException("Actor is not assigned to a canteen.")

        resolved_policy = validate_commission_rounding_policy(commission_rounding_policy)

        start_d = _parse_iso_date(start_date_raw, "start_date")
        end_d = _parse_iso_date(end_date_raw, "end_date")
        if start_d > end_d:
            raise ValidationDomainException(
                "start_date cannot be later than end_date.",
                code="INVALID_DATE_RANGE",
            )

        total_days = (end_d - start_d).days + 1
        if total_days > MAX_SUMMARY_RANGE_DAYS:
            raise ValidationDomainException(
                f"Date range cannot exceed {MAX_SUMMARY_RANGE_DAYS} days.",
                code="DATE_RANGE_TOO_LARGE",
            )

        start_utc = datetime.combine(start_d, time.min, tzinfo=IST).astimezone(timezone.utc)
        end_exclusive_utc = datetime.combine(
            end_d + timedelta(days=1), time.min, tzinfo=IST
        ).astimezone(timezone.utc)

        rows = self._settlement_repo.list_settlement_transactions(
            tenant_id=tenant_id,
            canteen_id=actor_canteen_id,
            start_utc=start_utc,
            end_exclusive_utc=end_exclusive_utc,
        )

        # Group by IST calendar date in a single pass.
        daily_agg: dict[str, list[int]] = {}
        for offset in range(total_days):
            day_str = (start_d + timedelta(days=offset)).isoformat()
            daily_agg[day_str] = [0, 0, 0, 0]  # [gross_paise, paid_cnt, refunded_paise, ref_cnt]

        for row in rows:
            occurred = row.occurred_at
            if occurred.tzinfo is None:
                occurred = occurred.replace(tzinfo=timezone.utc)
            day_str = occurred.astimezone(IST).date().isoformat()
            bucket = daily_agg.get(day_str)
            if bucket is None:
                continue
            status_upper = (row.status or "").strip().upper()
            amt = int(row.amount_paise)
            if status_upper in ("PAID", "CONFIRMED"):
                bucket[0] += amt
                bucket[1] += 1
            elif status_upper == "REFUNDED":
                bucket[2] += amt
                bucket[3] += 1

        daily_breakdowns: list[DailySettlementBreakdown] = []
        total_gross = 0
        daily_commission_sum = 0
        total_refunded = 0
        total_paid_count = 0
        total_refunded_count = 0

        for day_str, (gross, paid_cnt, refunded, ref_cnt) in daily_agg.items():
            breakdown = build_daily_breakdown(
                date_str=day_str,
                gross_paid_sales_paise=gross,
                refunded_total_paise=refunded,
                paid_count=paid_cnt,
                refunded_count=ref_cnt,
            )
            daily_breakdowns.append(breakdown)
            total_gross += breakdown.gross_paid_sales_paise
            daily_commission_sum += breakdown.platform_commission_paise
            total_refunded += breakdown.refunded_total_paise
            total_paid_count += breakdown.paid_count
            total_refunded_count += breakdown.refunded_count

        if resolved_policy == COMMISSION_ROUNDING_RANGE:
            total_commission = compute_platform_commission_paise(total_gross)
        else:
            total_commission = daily_commission_sum
        total_net_payout = total_gross - total_commission

        return {
            "canteen_id": str(actor_canteen_id),
            "currency": "INR",
            "timezone": "Asia/Kolkata",
            "platform_commission_rate_percent": PLATFORM_COMMISSION_PERCENT,
            "commission_rounding_policy": resolved_policy,
            "start_date": start_d.isoformat(),
            "end_date": end_d.isoformat(),
            "totals": {
                "gross_paid_sales_paise": total_gross,
                "platform_commission_paise": total_commission,
                "net_canteen_payout_paise": total_net_payout,
                "refunded_total_paise": total_refunded,
                "paid_count": total_paid_count,
                "refunded_count": total_refunded_count,
            },
            "daily": [item.to_dict() for item in daily_breakdowns],
        }
