"""ItemReview invariants and single-thread admin reply validation."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from domain.common.exceptions import (
    ForbiddenDomainException,
    ReviewAlreadyAnsweredException,
    ValidationDomainException,
)


@dataclass(frozen=True)
class ItemReviewEntity:
    """Validated consumer item review."""

    menu_item_id: UUID
    rating: int
    feedback_text: str = ""

    def __post_init__(self) -> None:
        if (
            isinstance(self.rating, bool)
            or not isinstance(self.rating, int)
            or not (1 <= self.rating <= 5)
        ):
            raise ValidationDomainException(
                "Rating must be an integer between 1 and 5.",
                code="INVALID_RATING",
            )
        cleaned = (self.feedback_text or "").strip()
        if len(cleaned) > 1000:
            raise ValidationDomainException(
                "Feedback text must be at most 1000 characters.",
                code="FEEDBACK_TOO_LONG",
            )
        object.__setattr__(self, "feedback_text", cleaned)


def validate_review_eligibility(*, order_status: str, order_user_id: UUID, actor_user_id: UUID) -> None:
    """Order must be COLLECTED and owned by the reviewing consumer."""
    if order_user_id != actor_user_id:
        raise ForbiddenDomainException("You can only review your own orders.")
    if order_status != "COLLECTED":
        raise ValidationDomainException(
            "Reviews can only be submitted for COLLECTED orders.",
            code="ORDER_NOT_COLLECTED",
        )


def validate_admin_reply(*, existing_reply: str | None, admin_reply: str) -> str:
    """Enforce single-thread admin reply (409 ALREADY_ANSWERED) and max length 500."""
    if existing_reply is not None:
        raise ReviewAlreadyAnsweredException()
    cleaned = (admin_reply or "").strip()
    if not cleaned:
        raise ValidationDomainException("admin_reply cannot be empty.", code="EMPTY_REPLY")
    if len(cleaned) > 500:
        raise ValidationDomainException(
            "admin_reply must be at most 500 characters.",
            code="REPLY_TOO_LONG",
        )
    return cleaned
