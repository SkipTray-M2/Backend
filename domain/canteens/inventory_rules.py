"""Pure domain invariants for concurrency-safe inventory stock ledger."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

from domain.common.exceptions import ValidationDomainException

VALID_MOVEMENT_TYPES = {"STOCK_IN", "WASTAGE", "ADJUSTMENT"}


def compute_next_stock(
    *,
    current_stock: Decimal | str | int | float,
    movement_type: str,
    quantity_delta: Decimal | str | int | float,
) -> tuple[Decimal, Decimal, bool]:
    """
    Validate movement and compute (normalized_delta, new_stock, is_sold_out).
    STOCK_IN must be positive; WASTAGE subtracts; ADJUSTMENT can be +/- non-zero.
    """
    normalized_type = (movement_type or "").strip().upper()
    if normalized_type not in VALID_MOVEMENT_TYPES:
        raise ValidationDomainException(
            "movement_type must be STOCK_IN, WASTAGE, or ADJUSTMENT.",
            code="INVALID_MOVEMENT_TYPE",
        )

    try:
        dec_current = Decimal(str(current_stock)).quantize(Decimal("0.01"))
        dec_delta = Decimal(str(quantity_delta)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValidationDomainException("Invalid stock quantity.", code="INVALID_QUANTITY") from exc

    if dec_delta == Decimal("0.00"):
        raise ValidationDomainException("quantity_delta must be non-zero.", code="INVALID_QUANTITY")

    if normalized_type == "STOCK_IN":
        if dec_delta <= Decimal("0.00"):
            raise ValidationDomainException(
                "STOCK_IN quantity_delta must be positive.",
                code="INVALID_QUANTITY",
            )
        signed_delta = dec_delta
    elif normalized_type == "WASTAGE":
        signed_delta = -abs(dec_delta)
    else:
        signed_delta = dec_delta

    new_stock = (dec_current + signed_delta).quantize(Decimal("0.01"))
    if new_stock < Decimal("0.00"):
        raise ValidationDomainException(
            "Insufficient stock: resulting current_stock cannot be negative.",
            code="NEGATIVE_STOCK_NOT_ALLOWED",
        )

    is_sold_out = new_stock == Decimal("0.00")
    return signed_delta, new_stock, is_sold_out


def validate_daily_food_quantities(
    *,
    prepared_qty: int,
    leftover_qty: int,
) -> tuple[int, int]:
    """Validate daily fresh-food closeout counts."""
    try:
        prep = int(prepared_qty)
        left = int(leftover_qty)
    except (TypeError, ValueError) as exc:
        raise ValidationDomainException("Quantities must be integers.", code="INVALID_QUANTITY") from exc

    if prep < 0 or left < 0:
        raise ValidationDomainException("Quantities cannot be negative.", code="INVALID_QUANTITY")
    if left > prep:
        raise ValidationDomainException(
            "leftover_qty cannot exceed prepared_qty.",
            code="INVALID_QUANTITY",
        )
    return prep, left
