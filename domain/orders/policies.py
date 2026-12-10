"""Pure-Python order policies."""

from __future__ import annotations

from collections.abc import Iterable

MAX_ORDER_ITEMS = 5


class MaxOrderItemsExceeded(ValueError):
    """Raised when an order contains more units than the domain limit."""


def ensure_max_order_items(quantities: Iterable[int]) -> int:
    """Return the total quantity, rejecting orders that exceed the server limit."""
    total = 0
    for quantity in quantities:
        if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity < 1:
            raise ValueError("Item quantities must be positive integers.")
        total += quantity
        if total > MAX_ORDER_ITEMS:
            raise MaxOrderItemsExceeded(
                f"An order may contain no more than {MAX_ORDER_ITEMS} items."
            )
    return total
