"""MenuItem, InventoryProduct, and CanteenTaxConfig domain entities and invariants."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import re
from uuid import UUID

from domain.common.exceptions import InsufficientStockException, ValidationDomainException

VEG_NON_VEG_VALUES: frozenset[str] = frozenset({"VEG", "NON_VEG", "EGG"})
INVENTORY_PRODUCT_TYPES: frozenset[str] = frozenset({"PACKAGED", "PREPARED", "RAW_MATERIAL", "BEVERAGE"})
INVENTORY_TX_TYPES: frozenset[str] = frozenset({"IN", "OUT", "ADJUSTMENT", "WASTE", "SALE"})
_TX_TYPE_ALIASES: dict[str, str] = {
    "STOCK_IN": "IN",
    "WASTAGE": "WASTE",
}
_GSTIN_REGEX = re.compile(r"^[0-9A-Z]{15}$")


def _to_decimal_2dp(value: Decimal | str | int | float, *, field_name: str) -> Decimal:
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValidationDomainException(f"Invalid decimal value for '{field_name}'.", code="INVALID_DECIMAL") from exc
    return dec.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


SHORT_DESCRIPTION_MAX_LENGTH = 200


@dataclass(frozen=True)
class MenuItemEntity:
    """Validated canteen menu item aggregate."""

    name: str
    price: Decimal
    veg_non_veg: str
    category: str
    prep_time_minutes: int = 10
    description: str = ""
    gst_rate_percent: Decimal | None = None
    hsn_code: str | None = None
    inv_product_id: UUID | None = None
    is_sold_out: bool = False
    is_available: bool = True
    short_description: str | None = None

    def __post_init__(self) -> None:
        cleaned_name = (self.name or "").strip()
        if not cleaned_name or len(cleaned_name) > 100:
            raise ValidationDomainException(
                "Menu item name must be between 1 and 100 characters.",
                code="INVALID_MENU_ITEM_NAME",
            )
        object.__setattr__(self, "name", cleaned_name)

        price_dec = _to_decimal_2dp(self.price, field_name="price")
        if price_dec < Decimal("0.00"):
            raise ValidationDomainException(
                "Menu item price must be non-negative.",
                code="INVALID_PRICE",
            )
        object.__setattr__(self, "price", price_dec)

        vnv = (self.veg_non_veg or "").strip().upper()
        if vnv not in VEG_NON_VEG_VALUES:
            raise ValidationDomainException(
                "veg_non_veg must be one of VEG, NON_VEG, or EGG.",
                code="INVALID_VEG_NON_VEG",
            )
        object.__setattr__(self, "veg_non_veg", vnv)

        cleaned_cat = (self.category or "").strip()
        if not cleaned_cat or len(cleaned_cat) > 64:
            raise ValidationDomainException(
                "Category must be between 1 and 64 characters.",
                code="INVALID_CATEGORY",
            )
        object.__setattr__(self, "category", cleaned_cat)

        if not isinstance(self.prep_time_minutes, int) or not (1 <= self.prep_time_minutes <= 120):
            raise ValidationDomainException(
                "prep_time_minutes must be between 1 and 120.",
                code="INVALID_PREP_TIME",
            )

        object.__setattr__(self, "description", (self.description or "").strip()[:500])
        if self.short_description is not None:
            if not isinstance(self.short_description, str):
                raise ValidationDomainException(
                    "short_description must be a string.",
                    code="INVALID_SHORT_DESCRIPTION",
                )
            trimmed_short = self.short_description.strip()
            if len(trimmed_short) > SHORT_DESCRIPTION_MAX_LENGTH:
                raise ValidationDomainException(
                    f"short_description must be at most {SHORT_DESCRIPTION_MAX_LENGTH} characters.",
                    code="INVALID_SHORT_DESCRIPTION",
                )
            object.__setattr__(self, "short_description", trimmed_short or None)

        if self.gst_rate_percent is not None:
            gst_dec = _to_decimal_2dp(self.gst_rate_percent, field_name="gst_rate_percent")
            if gst_dec < Decimal("0.00") or gst_dec > Decimal("28.00"):
                raise ValidationDomainException(
                    "gst_rate_percent must be between 0.00 and 28.00.",
                    code="INVALID_GST_RATE",
                )
            object.__setattr__(self, "gst_rate_percent", gst_dec)

        if self.hsn_code is not None:
            cleaned_hsn = self.hsn_code.strip()
            if len(cleaned_hsn) > 16:
                raise ValidationDomainException("HSN code must be at most 16 characters.", code="INVALID_HSN")
            object.__setattr__(self, "hsn_code", cleaned_hsn or None)


@dataclass(frozen=True)
class InventoryProductEntity:
    """Validated inventory product entity aligned with public.inv_products."""

    product_name: str
    product_type: str = "PREPARED"
    selling_price: Decimal = Decimal("0.00")
    current_stock: int = 0
    min_stock: int = 0
    category: str | None = None
    sku: str | None = None
    purchase_price: Decimal | None = None

    def __post_init__(self) -> None:
        cleaned_name = (self.product_name or "").strip()
        if not cleaned_name or len(cleaned_name) > 120:
            raise ValidationDomainException(
                "Product name must be between 1 and 120 characters.",
                code="INVALID_PRODUCT_NAME",
            )
        object.__setattr__(self, "product_name", cleaned_name)

        ptype = (self.product_type or "PREPARED").strip().upper()
        if ptype not in INVENTORY_PRODUCT_TYPES:
            raise ValidationDomainException(
                "product_type must be PACKAGED, PREPARED, RAW_MATERIAL, or BEVERAGE.",
                code="INVALID_PRODUCT_TYPE",
            )
        object.__setattr__(self, "product_type", ptype)

        sell_dec = _to_decimal_2dp(self.selling_price, field_name="selling_price")
        if sell_dec < Decimal("0.00"):
            raise ValidationDomainException("selling_price must be non-negative.", code="INVALID_PRICE")
        object.__setattr__(self, "selling_price", sell_dec)

        if self.purchase_price is not None:
            purch_dec = _to_decimal_2dp(self.purchase_price, field_name="purchase_price")
            if purch_dec < Decimal("0.00"):
                raise ValidationDomainException("purchase_price must be non-negative.", code="INVALID_PRICE")
            object.__setattr__(self, "purchase_price", purch_dec)

        if int(self.current_stock) < 0:
            raise InsufficientStockException("current_stock cannot be negative.")
        if int(self.min_stock) < 0:
            raise ValidationDomainException(
                "min_stock must be non-negative.",
                code="INVALID_MIN_STOCK",
            )


def normalize_transaction_type(transaction_type: str) -> str:
    """Normalize transaction type aliases (STOCK_IN->IN, WASTAGE->WASTE) to SQL enum."""
    raw = (transaction_type or "").strip().upper()
    normalized = _TX_TYPE_ALIASES.get(raw, raw)
    if normalized not in INVENTORY_TX_TYPES:
        raise ValidationDomainException(
            "transaction_type must be IN, OUT, ADJUSTMENT, WASTE, or SALE.",
            code="INVALID_TRANSACTION_TYPE",
        )
    return normalized


def compute_stock_delta(*, transaction_type: str, quantity: int) -> int:
    """Validate and return signed stock delta for a given inventory transaction type."""
    tx_type = normalize_transaction_type(transaction_type)
    if not isinstance(quantity, int) or quantity == 0:
        raise ValidationDomainException("quantity must be a non-zero integer.", code="INVALID_QUANTITY")

    if tx_type == "IN":
        if quantity < 0:
            raise ValidationDomainException("IN quantity must be positive.", code="INVALID_QUANTITY")
        return quantity
    if tx_type in {"WASTE", "OUT", "SALE"}:
        if quantity < 0:
            raise ValidationDomainException(f"{tx_type} quantity must be positive.", code="INVALID_QUANTITY")
        return -quantity
    return quantity


def apply_stock_movement(*, current_stock: int, transaction_type: str, quantity: int) -> tuple[int, int]:
    """Apply movement and return (delta, new_stock), raising InsufficientStockException if < 0."""
    delta = compute_stock_delta(transaction_type=transaction_type, quantity=quantity)
    new_stock = current_stock + delta
    if new_stock < 0:
        raise InsufficientStockException(
            f"Cannot reduce stock below 0 (current={current_stock}, delta={delta})."
        )
    return delta, new_stock


@dataclass(frozen=True)
class CanteenTaxConfigEntity:
    """Validated GST/tax configuration for a canteen."""

    gst_rate_percent: Decimal
    is_tax_inclusive: bool = True
    gstin: str | None = None

    def __post_init__(self) -> None:
        gst_dec = _to_decimal_2dp(self.gst_rate_percent, field_name="gst_rate_percent")
        if gst_dec < Decimal("0.00") or gst_dec > Decimal("28.00"):
            raise ValidationDomainException(
                "gst_rate_percent must be between 0.00 and 28.00.",
                code="INVALID_GST_RATE",
            )
        object.__setattr__(self, "gst_rate_percent", gst_dec)

        if self.gstin is not None:
            cleaned_gstin = self.gstin.strip().upper()
            if cleaned_gstin and not _GSTIN_REGEX.fullmatch(cleaned_gstin):
                raise ValidationDomainException(
                    "GSTIN must be a valid 15-character alphanumeric identifier.",
                    code="INVALID_GSTIN",
                )
            object.__setattr__(self, "gstin", cleaned_gstin or None)


def resolve_effective_special(
    *,
    is_special: bool,
    special_tag: str | None,
    special_expires_at: datetime | None,
    now_utc: datetime,
) -> tuple[bool, str | None]:
    """Downgrade expired daily specials to (False, None) without mutating pricing."""
    if not is_special:
        return False, None
    if special_expires_at is not None:
        exp_utc = (
            special_expires_at.replace(tzinfo=timezone.utc)
            if special_expires_at.tzinfo is None
            else special_expires_at.astimezone(timezone.utc)
        )
        if exp_utc <= now_utc:
            return False, None
    return True, special_tag
