"""Menu item domain invariants for PRD 3B Canteen Administration."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from domain.common.exceptions import ValidationDomainException

VALID_VEG_NON_VEG = frozenset({"VEG", "NON_VEG", "EGG"})
MAX_MENU_NAME_LENGTH = 100
MIN_PREP_TIME = 1
MAX_PREP_TIME = 120


@dataclass(frozen=True)
class ValidatedMenuItem:
    name: str
    price: Decimal
    veg_non_veg: str
    category: str
    prep_time_minutes: int
    gst_rate_percent: Decimal | None
    hsn_code: str


def _parse_decimal(raw: Decimal | str | float, field: str) -> Decimal:
    try:
        return Decimal(str(raw)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValidationDomainException(
            f"Invalid decimal value for '{field}'.",
            code="INVALID_DECIMAL",
        ) from exc


def validate_menu_item_fields(
    *,
    name: str,
    price: Decimal | str | float,
    veg_non_veg: str,
    category: str = "Meals",
    prep_time_minutes: int = 10,
    gst_rate_percent: Decimal | str | float | None = None,
    hsn_code: str = "996331",
) -> ValidatedMenuItem:
    cleaned_name = (name or "").strip()
    if not cleaned_name or len(cleaned_name) > MAX_MENU_NAME_LENGTH:
        raise ValidationDomainException(
            f"Menu item name must be 1 to {MAX_MENU_NAME_LENGTH} characters.",
            code="INVALID_MENU_NAME",
        )

    parsed_price = _parse_decimal(price, "price")
    if parsed_price < Decimal("0.00"):
        raise ValidationDomainException("Price must be >= 0.", code="INVALID_PRICE")

    veg_enum = (veg_non_veg or "").strip().upper()
    if veg_enum not in VALID_VEG_NON_VEG:
        raise ValidationDomainException(
            f"veg_non_veg must be one of {sorted(VALID_VEG_NON_VEG)}.",
            code="INVALID_VEG_NON_VEG",
        )

    cleaned_category = (category or "").strip()
    if not cleaned_category or len(cleaned_category) > 80:
        raise ValidationDomainException(
            "Category must be 1 to 80 characters.",
            code="INVALID_CATEGORY",
        )

    if (
        isinstance(prep_time_minutes, bool)
        or not isinstance(prep_time_minutes, int)
        or not (MIN_PREP_TIME <= prep_time_minutes <= MAX_PREP_TIME)
    ):
        raise ValidationDomainException(
            f"prep_time_minutes must be between {MIN_PREP_TIME} and {MAX_PREP_TIME}.",
            code="INVALID_PREP_TIME",
        )

    parsed_gst: Decimal | None = None
    if gst_rate_percent is not None:
        parsed_gst = _parse_decimal(gst_rate_percent, "gst_rate_percent")
        if not (Decimal("0.00") <= parsed_gst <= Decimal("28.00")):
            raise ValidationDomainException(
                "gst_rate_percent must be between 0.00 and 28.00.",
                code="INVALID_GST_RATE",
            )

    cleaned_hsn = (hsn_code or "996331").strip()[:16] or "996331"
    return ValidatedMenuItem(
        name=cleaned_name,
        price=parsed_price,
        veg_non_veg=veg_enum,
        category=cleaned_category,
        prep_time_minutes=prep_time_minutes,
        gst_rate_percent=parsed_gst,
        hsn_code=cleaned_hsn,
    )
