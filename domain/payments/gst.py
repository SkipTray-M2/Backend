"""Pure integer-paise GST calculation and rounding helpers."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from domain.canteens.tax_rules import validate_tax_config
from domain.common.exceptions import ValidationDomainException

BASIS_POINTS_SCALE = 10_000


@dataclass(frozen=True)
class GstBreakdown:
    """Server-calculated GST breakdown stored and charged in integer paise."""

    subtotal_paise: int
    gst_rate_percent: Decimal
    gst_rate_bps: int
    gst_amount_paise: int
    total_paise: int
    is_tax_inclusive: bool


def rupees_to_paise_exact(raw_amount: Decimal | str | int) -> int:
    """Convert a trusted non-float decimal/string/int rupee price into integer paise."""
    if isinstance(raw_amount, (bool, float)) or raw_amount is None:
        raise ValidationDomainException(
            "Menu item price must be a non-float decimal value.",
            code="INVALID_AMOUNT",
        )
    try:
        dec = Decimal(str(raw_amount).strip())
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValidationDomainException(
            "Menu item price is malformed.",
            code="INVALID_AMOUNT",
        ) from exc

    if not dec.is_finite() or dec < Decimal(0):
        raise ValidationDomainException(
            "Menu item price must be non-negative.",
            code="INVALID_AMOUNT",
        )
    return int((dec * Decimal(100)).to_integral_value(rounding=ROUND_HALF_UP))


def round_half_up_ratio(numerator: int, denominator: int) -> int:
    """Exact non-negative integer half-up division on rational numerator / denominator."""
    if isinstance(denominator, bool) or not isinstance(denominator, int) or denominator <= 0:
        raise ValidationDomainException(
            "GST denominator must be positive.",
            code="INVALID_GST_RATE",
        )
    if isinstance(numerator, bool) or not isinstance(numerator, int) or numerator < 0:
        raise ValidationDomainException(
            "Monetary numerator cannot be negative.",
            code="INVALID_AMOUNT",
        )
    return (2 * numerator + denominator) // (2 * denominator)


def normalize_gst_rate_to_bps(
    gst_rate_percent: Decimal | str | int,
    *,
    is_tax_inclusive: bool = True,
    gstin: str = "",
) -> tuple[Decimal, int]:
    """Validate GST rate (0.00%..28.00%) and normalize to exact integer basis points."""
    if isinstance(gst_rate_percent, (bool, float)) or gst_rate_percent is None:
        raise ValidationDomainException("Invalid GST rate.", code="INVALID_GST_RATE")
    try:
        raw_dec = Decimal(str(gst_rate_percent).strip())
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValidationDomainException("Invalid GST rate.", code="INVALID_GST_RATE") from exc

    if not raw_dec.is_finite() or raw_dec < Decimal(0) or raw_dec > Decimal(28):
        raise ValidationDomainException(
            "gst_rate_percent must be between 0 and 28.",
            code="INVALID_GST_RATE",
        )

    validated = validate_tax_config(
        gst_rate_percent=raw_dec,
        gstin=gstin,
        is_tax_inclusive=is_tax_inclusive,
    )
    dec_rate: Decimal = validated["gst_rate_percent"]
    if raw_dec != dec_rate:
        raise ValidationDomainException(
            "gst_rate_percent supports at most 2 decimal places.",
            code="INVALID_GST_RATE",
        )
    rate_bps = int((dec_rate * 100).to_integral_exact())
    return dec_rate, rate_bps


def calculate_gst_breakdown(
    *,
    subtotal_paise: int,
    gst_rate_percent: Decimal | str | int,
    is_tax_inclusive: bool,
) -> GstBreakdown:
    """Calculate GST and final payable total strictly in integer paise."""
    if (
        isinstance(subtotal_paise, bool)
        or not isinstance(subtotal_paise, int)
        or subtotal_paise <= 0
    ):
        raise ValidationDomainException(
            "Payment amount must be greater than zero.",
            code="INVALID_AMOUNT",
        )
    if not isinstance(is_tax_inclusive, bool):
        raise ValidationDomainException(
            "is_tax_inclusive must be a boolean.",
            code="INVALID_TAX_CONFIG",
        )

    rate_dec, rate_bps = normalize_gst_rate_to_bps(
        gst_rate_percent,
        is_tax_inclusive=is_tax_inclusive,
    )

    if rate_bps == 0:
        gst_amount_paise = 0
        total_paise = subtotal_paise
    elif is_tax_inclusive:
        # Inclusive pricing: subtotal_paise already contains GST; extract rounded GST component.
        gst_amount_paise = round_half_up_ratio(
            subtotal_paise * rate_bps,
            BASIS_POINTS_SCALE + rate_bps,
        )
        total_paise = subtotal_paise
    else:
        # Exclusive pricing: compute half-up rounded GST on subtotal_paise and add to total.
        gst_amount_paise = round_half_up_ratio(
            subtotal_paise * rate_bps,
            BASIS_POINTS_SCALE,
        )
        total_paise = subtotal_paise + gst_amount_paise

    if total_paise <= 0:
        raise ValidationDomainException(
            "Payment amount must be greater than zero.",
            code="INVALID_AMOUNT",
        )

    return GstBreakdown(
        subtotal_paise=subtotal_paise,
        gst_rate_percent=rate_dec,
        gst_rate_bps=rate_bps,
        gst_amount_paise=gst_amount_paise,
        total_paise=total_paise,
        is_tax_inclusive=is_tax_inclusive,
    )


def split_gst_paise(
    gst_amount_paise: int,
    *,
    is_interstate: bool = False,
) -> tuple[int, int, int]:
    """Split persisted integer-paise GST into (cgst_paise, sgst_paise, igst_paise)."""
    if isinstance(gst_amount_paise, bool) or not isinstance(gst_amount_paise, int) or gst_amount_paise < 0:
        raise ValidationDomainException(
            "gst_amount_paise must be a non-negative integer.",
            code="INVALID_AMOUNT",
        )
    if gst_amount_paise == 0:
        return 0, 0, 0
    if is_interstate:
        return 0, 0, gst_amount_paise
    cgst_paise = gst_amount_paise // 2
    sgst_paise = gst_amount_paise - cgst_paise
    return cgst_paise, sgst_paise, 0
