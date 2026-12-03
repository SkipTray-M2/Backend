"""Tax configuration domain invariants for PRD 3B."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from domain.common.exceptions import ValidationDomainException


@dataclass(frozen=True)
class ValidatedTaxConfig:
    gst_rate_percent: Decimal
    is_tax_inclusive: bool
    gstin: str | None


def validate_tax_config(
    *,
    gst_rate_percent: Decimal | str | float,
    is_tax_inclusive: bool = True,
    gstin: str | None = None,
) -> ValidatedTaxConfig:
    try:
        rate = Decimal(str(gst_rate_percent)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValidationDomainException(
            "Invalid gst_rate_percent.", code="INVALID_GST_RATE"
        ) from exc

    if not (Decimal("0.00") <= rate <= Decimal("28.00")):
        raise ValidationDomainException(
            "gst_rate_percent must be between 0.00 and 28.00.",
            code="INVALID_GST_RATE",
        )

    cleaned_gstin = (gstin or "").strip().upper() or None
    if cleaned_gstin is not None and len(cleaned_gstin) > 20:
        raise ValidationDomainException(
            "GSTIN must be at most 20 characters.", code="INVALID_GSTIN"
        )

    return ValidatedTaxConfig(
        gst_rate_percent=rate,
        is_tax_inclusive=bool(is_tax_inclusive),
        gstin=cleaned_gstin,
    )
