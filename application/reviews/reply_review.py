"""Use cases for Canteen Admin review listing and single-thread replies."""

from __future__ import annotations

from datetime import datetime, timezone as dt_timezone
from typing import Any
from uuid import UUID

from application.common.uow import UnitOfWork
from application.ports import CanteenReviewRepository
from domain.common.exceptions import (
    ConflictDomainException,
    ForbiddenDomainException,
    NotFoundDomainException,
    ValidationDomainException,
)


def list_canteen_reviews(*, actor, review_repo: CanteenReviewRepository) -> list[Any]:
    if getattr(actor, "canteen_id", None) is None:
        raise ForbiddenDomainException("Canteen assignment is required.")
    return review_repo.list_reviews(tenant_id=actor.tenant_id, canteen_id=actor.canteen_id)


def reply_review(
    *,
    actor,
    review_id: UUID,
    admin_reply: str,
    review_repo: CanteenReviewRepository,
    uow: UnitOfWork,
) -> Any:
    """Post a single-thread admin reply (max 500 chars; 409 ALREADY_ANSWERED if already replied)."""
    if getattr(actor, "canteen_id", None) is None:
        raise ForbiddenDomainException("Canteen assignment is required.")

    cleaned_reply = (admin_reply or "").strip()
    if not cleaned_reply or len(cleaned_reply) > 500:
        raise ValidationDomainException(
            "admin_reply must be between 1 and 500 characters.",
            code="INVALID_REPLY",
        )

    with uow:
        review = review_repo.get_review_for_update(
            review_id=review_id,
            tenant_id=actor.tenant_id,
            canteen_id=actor.canteen_id,
        )
        if review is None:
            raise NotFoundDomainException("Review not found in your canteen.", code="REVIEW_NOT_FOUND")

        if review.admin_reply is not None:
            raise ConflictDomainException(
                "This review has already been answered.",
                code="ALREADY_ANSWERED",
            )

        return review_repo.save_reply(
            review,
            admin_reply=cleaned_reply,
            replied_by=actor.id,
            replied_at=datetime.now(dt_timezone.utc),
        )
