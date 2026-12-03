"""Domain invariants for consumer item reviews and admin single-thread replies."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from domain.common.exceptions import DomainException, ValidationDomainException

MAX_REVIEW_FEEDBACK_LENGTH = 1000
MAX_ADMIN_REPLY_LENGTH = 500


class ReviewAlreadyAnsweredException(DomainException):
    def __init__(self) -> None:
        super().__init__(
            "This review has already received an admin reply.",
            code="ALREADY_ANSWERED",
            http_status=409,
        )


class ReviewAlreadyExistsException(DomainException):
    def __init__(self) -> None:
        super().__init__(
            "A review has already been submitted for this menu item in this order.",
            code="REVIEW_ALREADY_EXISTS",
            http_status=409,
        )


@dataclass(frozen=True)
class ValidatedReviewInput:
    menu_item_id: UUID
    rating: int
    feedback_text: str | None


def validate_review_entry(
    *,
    menu_item_id: UUID,
    rating: int,
    feedback_text: str | None,
) -> ValidatedReviewInput:
    if (
        isinstance(rating, bool)
        or not isinstance(rating, int)
        or not (1 <= rating <= 5)
    ):
        raise ValidationDomainException(
            "Rating must be an integer between 1 and 5.",
            code="INVALID_RATING",
        )
    cleaned_feedback = feedback_text.strip() if feedback_text is not None else None
    if cleaned_feedback == "":
        cleaned_feedback = None
    if (
        cleaned_feedback is not None
        and len(cleaned_feedback) > MAX_REVIEW_FEEDBACK_LENGTH
    ):
        raise ValidationDomainException(
            f"feedback_text must be at most {MAX_REVIEW_FEEDBACK_LENGTH} characters.",
            code="FEEDBACK_TOO_LONG",
        )
    return ValidatedReviewInput(
        menu_item_id=menu_item_id,
        rating=rating,
        feedback_text=cleaned_feedback,
    )


def validate_admin_reply(*, existing_reply: str | None, reply_text: str) -> str:
    if existing_reply is not None:
        raise ReviewAlreadyAnsweredException()
    cleaned = (reply_text or "").strip()
    if not cleaned or len(cleaned) > MAX_ADMIN_REPLY_LENGTH:
        raise ValidationDomainException(
            f"admin_reply must be between 1 and {MAX_ADMIN_REPLY_LENGTH} characters.",
            code="INVALID_ADMIN_REPLY",
        )
    return cleaned
