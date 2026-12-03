"""Pure domain validation rules for canteen menu items."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
import re

from domain.common.exceptions import ValidationDomainException

VALID_VEG_NON_VEG = {"VEG", "NON_VEG", "EGG"}
_HSN_REGEX = re.compile(r"^[0-9]{4,8}$")


def validate_menu_item_data(
    *,
    name: str,
    price: Decimal | str | int | float,
    veg_non_veg: str,
    category: str,
    prep_time_minutes: int,
    gst_rate_percent: Decimal | str | int | float = Decimal("5.00"),
    hsn_code: str = "996331",
) -> dict:
    """Validate and normalize menu item fields according to PRD 3B invariants."""
    cleaned_name = (name or "").strip()
    if not cleaned_name or len(cleaned_name) > 100:
        raise ValidationDomainException(
            "Menu item name must be between 1 and 100 characters.",
            code="INVALID_MENU_ITEM_NAME",
        )

    try:
        dec_price = Decimal(str(price)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValidationDomainException("Invalid menu item price.", code="INVALID_PRICE") from exc
    if dec_price < Decimal("0.00"):
        raise ValidationDomainException("Price must be >= 0.", code="INVALID_PRICE")

    normalized_veg = (veg_non_veg or "").strip().upper()
    if normalized_veg not in VALID_VEG_NON_VEG:
        raise ValidationDomainException(
            "veg_non_veg must be one of VEG, NON_VEG, or EGG.",
            code="INVALID_DIETARY_TAG",
        )

    cleaned_category = (category or "").strip()
    if not cleaned_category or len(cleaned_category) > 80:
        raise ValidationDomainException(
            "Category must be between 1 and 80 characters.",
            code="INVALID_CATEGORY",
        )

    try:
        parsed_prep = int(prep_time_minutes)
    except (TypeError, ValueError) as exc:
        raise ValidationDomainException(
            "prep_time_minutes must be a positive integer.",
            code="INVALID_PREP_TIME",
        ) from exc
    if parsed_prep < 1:
        raise ValidationDomainException(
            "prep_time_minutes must be at least 1.",
            code="INVALID_PREP_TIME",
        )

    try:
        dec_gst = Decimal(str(gst_rate_percent)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValidationDomainException("Invalid GST rate.", code="INVALID_GST_RATE") from exc
    if dec_gst < Decimal("0.00") or dec_gst > Decimal("28.00"):
        raise ValidationDomainException(
            "gst_rate_percent must be between 0 and 28.",
            code="INVALID_GST_RATE",
        )

    cleaned_hsn = (hsn_code or "").strip()
    if not _HSN_REGEX.fullmatch(cleaned_hsn):
        raise ValidationDomainException(
            "hsn_code must be a 4 to 8 digit numeric code.",
            code="INVALID_HSN_CODE",
        )

    return {
        "name": cleaned_name,
        "price": dec_price,
        "veg_non_veg": normalized_veg,
        "category": cleaned_category,
        "prep_time_minutes": parsed_prep,
        "gst_rate_percent": dec_gst,
        "hsn_code": cleaned_hsn,
    }
