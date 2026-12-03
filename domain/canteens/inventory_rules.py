"""Inventory and daily food ledger invariants for PRD 3B."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from domain.common.exceptions import DomainException, ValidationDomainException

VALID_PRODUCT_TYPES = frozenset({"PACKAGED", "PREPARED", "RAW_MATERIAL", "BEVERAGE"})

_MOVEMENT_ALIASES: dict[str, str] = {
    "STOCK_IN": "IN",
    "IN": "IN",
    "WASTAGE": "WASTE",
    "WASTE": "WASTE",
    "OUT": "OUT",
    "ADJUSTMENT": "ADJUSTMENT",
}


class InsufficientStockException(DomainException):
    def __init__(self, product_name: str = "Product") -> None:
        super().__init__(
            f"Stock reduction for '{product_name}' cannot go below zero.",
            code="INSUFFICIENT_STOCK",
            http_status=400,
        )


def _to_decimal_2dp(raw: Decimal | str | float, field: str) -> Decimal:
    try:
        return Decimal(str(raw)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValidationDomainException(
            f"Invalid numeric value for '{field}'.",
            code="INVALID_QUANTITY",
        ) from exc


def validate_product_type(raw_type: str) -> str:
    normalized = (raw_type or "PACKAGED").strip().upper()
    if normalized not in VALID_PRODUCT_TYPES:
        raise ValidationDomainException(
            f"product_type must be one of {sorted(VALID_PRODUCT_TYPES)}.",
            code="INVALID_PRODUCT_TYPE",
        )
    return normalized


def compute_stock_movement(
    *,
    current_stock: Decimal,
    transaction_type: str,
    quantity: Decimal | str | float,
    product_name: str = "Product",
) -> tuple[str, Decimal, Decimal, bool]:
    """
    Compute (db_enum_type, signed_delta, new_stock, is_sold_out_synced).
    Supports STOCK_IN/IN (+), WASTAGE/WASTE/OUT (-), and ADJUSTMENT (signed).
    """
    raw_type = (transaction_type or "").strip().upper()
    db_type = _MOVEMENT_ALIASES.get(raw_type)
    if db_type is None:
        raise ValidationDomainException(
            "Unsupported transaction_type. Use STOCK_IN, WASTAGE, OUT, or ADJUSTMENT.",
            code="INVALID_TRANSACTION_TYPE",
        )

    qty = _to_decimal_2dp(quantity, "quantity")
    if db_type == "IN":
        if qty <= Decimal("0.00"):
            raise ValidationDomainException(
                "STOCK_IN quantity must be positive.", code="INVALID_QUANTITY"
            )
        signed_delta = qty
    elif db_type in {"WASTE", "OUT"}:
        if qty <= Decimal("0.00"):
            raise ValidationDomainException(
                f"{raw_type} quantity must be positive.", code="INVALID_QUANTITY"
            )
        signed_delta = -qty
    else:
        if qty == Decimal("0.00"):
            raise ValidationDomainException(
                "ADJUSTMENT quantity cannot be zero.", code="INVALID_QUANTITY"
            )
        signed_delta = qty

    new_stock = (Decimal(str(current_stock)) + signed_delta).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    if new_stock < Decimal("0.00"):
        raise InsufficientStockException(product_name)

    return db_type, signed_delta, new_stock, (new_stock == Decimal("0.00"))


def validate_daily_food_quantities(
    *,
    opening_quantity: Decimal | str | float,
    sold_quantity: Decimal | str | float = 0,
    wasted_quantity: Decimal | str | float = 0,
) -> tuple[Decimal, Decimal, Decimal]:
    opening = _to_decimal_2dp(opening_quantity, "opening_quantity")
    sold = _to_decimal_2dp(sold_quantity, "sold_quantity")
    wasted = _to_decimal_2dp(wasted_quantity, "wasted_quantity")
    if opening < Decimal("0.00") or sold < Decimal("0.00") or wasted < Decimal("0.00"):
        raise ValidationDomainException(
            "Daily food quantities must be non-negative.",
            code="INVALID_DAILY_FOOD_QUANTITY",
        )
    return opening, sold, wasted
