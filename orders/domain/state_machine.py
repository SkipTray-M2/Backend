"""Pure domain order state machine for forward-only lifecycle transitions."""

from orders.domain.exceptions import InvalidOrderTransitionException

VALID_TRANSITIONS: dict[str, set[str]] = {
    "PLACED": {"ACCEPTED", "REJECTED"},
    "ACCEPTED": {"PREPARING"},
    "PREPARING": {"READY"},
    "READY": {"COLLECTED"},
    "REJECTED": set(),
    "COLLECTED": set(),
}

TIMESTAMP_FIELD_BY_STATUS: dict[str, str] = {
    "ACCEPTED": "accepted_at",
    "PREPARING": "preparation_started_at",
    "READY": "ready_at",
    "COLLECTED": "collected_at",
}


def validate_transition(
    current_status: str,
    target_status: str,
    *,
    via_pickup_flow: bool = False,
) -> str | None:
    """
    Validate a forward-only order status transition.
    Returns the lifecycle timestamp field name to stamp, if any.
    """
    allowed = VALID_TRANSITIONS.get(current_status, set())
    if target_status not in allowed:
        raise InvalidOrderTransitionException(
            f"Cannot transition order from '{current_status}' to '{target_status}'."
        )

    if current_status == "READY" and target_status == "COLLECTED" and not via_pickup_flow:
        raise InvalidOrderTransitionException(
            "READY -> COLLECTED transition is only permitted via VerifyPickupOTP or ManualCollectionOverride."
        )

    return TIMESTAMP_FIELD_BY_STATUS.get(target_status)
