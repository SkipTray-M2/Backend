"""Order state machine transitions and tax calculation rules (pure stdlib)."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from domain.common.exceptions import DomainException, ValidationDomainException

NON_TERMINAL_ORDER_STATUSES: tuple[str, ...] = (
    "PLACED",
    "ACCEPTED",
    "PREPARING",
    "READY",
)
TERMINAL_ORDER_STATUSES: tuple[str, ...] = (
    "COLLECTED",
    "REJECTED",
    "CANCELLED",
    "NO_SHOW",
)

VALID_ORDER_TRANSITIONS: dict[str, frozenset[str]] = {
    "PLACED": frozenset({"ACCEPTED", "REJECTED", "CANCELLED"}),
    "ACCEPTED": frozenset({"PREPARING"}),
    "PREPARING": frozenset({"READY"}),
    "READY": frozenset({"COLLECTED", "NO_SHOW"}),
    "COLLECTED": frozenset(),
    "REJECTED": frozenset(),
    "CANCELLED": frozenset(),
    "NO_SHOW": frozenset(),
}

ActorScope = Literal["CONSUMER", "STAFF", "ADMIN"]


class InvalidOrderTransitionException(DomainException):
    def __init__(
        self,
        message: str,
        *,
        code: str = "INVALID_ORDER_STATUS",
        http_status: int = 409,
    ) -> None:
        super().__init__(message, code=code, http_status=http_status)


def validate_order_transition(
    current_status: str,
    target_status: str,
    *,
    actor_scope: ActorScope,
) -> None:
    allowed = VALID_ORDER_TRANSITIONS.get(current_status, frozenset())
    if actor_scope == "CONSUMER":
        if current_status != "PLACED" or target_status != "CANCELLED":
            if target_status == "CANCELLED" and current_status != "PLACED":
                raise InvalidOrderTransitionException(
                    f"Order cannot be cancelled in '{current_status}' status.",
                    code="ORDER_ALREADY_ACCEPTED",
                    http_status=409,
                )
            raise InvalidOrderTransitionException(
                f"Consumer cannot transition order from '{current_status}' to '{target_status}'."
            )
        return

    if target_status not in allowed:
        raise InvalidOrderTransitionException(
            f"Cannot transition order from '{current_status}' to '{target_status}'."
        )


@dataclass(frozen=True)
class PricedOrderLine:
    unit_price: Decimal
    quantity: int
    gst_rate_percent: Decimal | None


def compute_order_tax_and_total(
    lines: list[PricedOrderLine],
    *,
    canteen_gst_rate_percent: Decimal,
    is_tax_inclusive: bool,
) -> tuple[Decimal, Decimal, Decimal]:
    """
    Compute (food_subtotal, total_tax_amount, gross_total) quantized to 2 decimal places.
    Uses item-level gst_rate_percent if provided, falling back to canteen_gst_rate_percent.
    """
    if not lines:
        raise ValidationDomainException(
            "Order must contain at least one item.", code="EMPTY_ITEMS"
        )

    two_dp = Decimal("0.01")
    hundred = Decimal(100)
    subtotal = Decimal("0.00")
    total_tax = Decimal("0.00")

    for line in lines:
        line_gross = (line.unit_price * Decimal(line.quantity)).quantize(
            two_dp, rounding=ROUND_HALF_UP
        )
        rate = (
            line.gst_rate_percent
            if line.gst_rate_percent is not None
            else canteen_gst_rate_percent
        )
        rate = max(rate, Decimal("0.00"))

        if is_tax_inclusive:
            if rate > Decimal("0.00"):
                line_tax = (line_gross * rate / (hundred + rate)).quantize(
                    two_dp, rounding=ROUND_HALF_UP
                )
            else:
                line_tax = Decimal("0.00")
            line_base = line_gross - line_tax
        else:
            line_base = line_gross
            line_tax = (line_base * rate / hundred).quantize(
                two_dp, rounding=ROUND_HALF_UP
            )

        subtotal += line_base
        total_tax += line_tax

    subtotal = subtotal.quantize(two_dp, rounding=ROUND_HALF_UP)
    total_tax = total_tax.quantize(two_dp, rounding=ROUND_HALF_UP)
    gross_total = (subtotal + total_tax).quantize(two_dp, rounding=ROUND_HALF_UP)
    return subtotal, total_tax, gross_total
