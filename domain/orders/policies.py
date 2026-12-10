"""Pure-Python order policies."""

from __future__ import annotations

from collections.abc import Iterable

DEFAULT_MAX_ORDER_ITEMS = 5


class MaxOrderItemsExceeded(ValueError):
    """Raised when an order contains more units than the canteen's configured limit."""

    def __init__(self, message: str, *, max_items: int) -> None:
        super().__init__(message)
        self.max_items = max_items


def resolve_max_items_per_order(raw_value: object) -> int:
    """Resolve a canteen's max_items_per_order, falling back safely to 5."""
    if isinstance(raw_value, bool) or raw_value is None:
        return DEFAULT_MAX_ORDER_ITEMS
    if isinstance(raw_value, int):
        return raw_value if raw_value > 0 else DEFAULT_MAX_ORDER_ITEMS
    if isinstance(raw_value, str):
        try:
            parsed = int(raw_value.strip())
        except ValueError:
            return DEFAULT_MAX_ORDER_ITEMS
        return parsed if parsed > 0 else DEFAULT_MAX_ORDER_ITEMS
    return DEFAULT_MAX_ORDER_ITEMS


def ensure_max_order_items(
    quantities: Iterable[int],
    *,
    max_items: int | None = None,
) -> int:
    """Return the total quantity, rejecting orders that exceed the configured limit."""
    limit = (
        resolve_max_items_per_order(max_items)
        if max_items is None or isinstance(max_items, bool) or not isinstance(max_items, int) or max_items <= 0
        else max_items
    )
    total = 0
    for quantity in quantities:
        if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity < 1:
            raise ValueError("Item quantities must be positive integers.")
        total += quantity
        if total > limit:
            raise MaxOrderItemsExceeded(
                f"An order may contain no more than {limit} items.",
                max_items=limit,
            )
    return total
