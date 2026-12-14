"""Pure integer-paise settlement calculation helpers for Canteen Admin summaries (Task 39)."""

from __future__ import annotations

from dataclasses import dataclass

from domain.common.exceptions import ValidationDomainException
from domain.payments.gst import round_half_up_ratio

PLATFORM_COMMISSION_PERCENT = 3
ELIGIBLE_PAID_STATUSES = frozenset({"PAID", "CONFIRMED"})
COMPLETED_REFUND_STATUSES = frozenset({"REFUNDED"})

COMMISSION_ROUNDING_DAILY = "DAILY"
COMMISSION_ROUNDING_RANGE = "RANGE"
VALID_COMMISSION_ROUNDING_POLICIES = frozenset(
    {COMMISSION_ROUNDING_DAILY, COMMISSION_ROUNDING_RANGE}
)
DEFAULT_COMMISSION_ROUNDING_POLICY = COMMISSION_ROUNDING_DAILY


def validate_commission_rounding_policy(policy: str | None) -> str:
    """Validate and normalize the configured commission rounding policy ('DAILY' or 'RANGE')."""
    if policy is None or not str(policy).strip():
        return DEFAULT_COMMISSION_ROUNDING_POLICY
    normalized = str(policy).strip().upper()
    if normalized not in VALID_COMMISSION_ROUNDING_POLICIES:
        raise ValidationDomainException(
            "SETTLEMENT_COMMISSION_ROUNDING_POLICY must be 'DAILY' or 'RANGE'.",
            code="INVALID_COMMISSION_ROUNDING_POLICY",
        )
    return normalized


@dataclass(frozen=True)
class DailySettlementBreakdown:
    """Integer-paise settlement breakdown for a single calendar day."""

    date: str
    gross_paid_sales_paise: int
    platform_commission_paise: int
    net_canteen_payout_paise: int
    refunded_total_paise: int
    paid_count: int
    refunded_count: int

    def to_dict(self) -> dict[str, object]:
        return {
            "date": self.date,
            "gross_paid_sales_paise": self.gross_paid_sales_paise,
            "platform_commission_paise": self.platform_commission_paise,
            "net_canteen_payout_paise": self.net_canteen_payout_paise,
            "refunded_total_paise": self.refunded_total_paise,
            "paid_count": self.paid_count,
            "refunded_count": self.refunded_count,
        }


def compute_platform_commission_paise(gross_paid_sales_paise: int) -> int:
    """Compute 3% platform commission in integer paise using half-up rounding."""
    if isinstance(gross_paid_sales_paise, bool) or not isinstance(gross_paid_sales_paise, int):
        raise ValidationDomainException(
            "gross_paid_sales_paise must be an integer.",
            code="INVALID_AMOUNT",
        )
    if gross_paid_sales_paise < 0:
        raise ValidationDomainException(
            "gross_paid_sales_paise cannot be negative.",
            code="INVALID_AMOUNT",
        )
    return round_half_up_ratio(gross_paid_sales_paise * PLATFORM_COMMISSION_PERCENT, 100)


def build_daily_breakdown(
    *,
    date_str: str,
    gross_paid_sales_paise: int,
    refunded_total_paise: int,
    paid_count: int,
    refunded_count: int,
) -> DailySettlementBreakdown:
    """Compute daily 3% commission and net payout in integer paise."""
    commission_paise = compute_platform_commission_paise(gross_paid_sales_paise)
    net_payout_paise = gross_paid_sales_paise - commission_paise
    return DailySettlementBreakdown(
        date=date_str,
        gross_paid_sales_paise=gross_paid_sales_paise,
        platform_commission_paise=commission_paise,
        net_canteen_payout_paise=net_payout_paise,
        refunded_total_paise=refunded_total_paise,
        paid_count=paid_count,
        refunded_count=refunded_count,
    )
