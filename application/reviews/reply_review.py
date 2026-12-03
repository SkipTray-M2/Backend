"""Use cases for Canteen Admin review listing and single-thread replies."""

from __future__ import annotations

from uuid import UUID

from django.utils import timezone

from domain.common.exceptions import (
    ConflictDomainException,
    ForbiddenDomainException,
    NotFoundDomainException,
    ValidationDomainException,
)
from infrastructure.persistence.models import PublicReview
from infrastructure.persistence.uow import DjangoUnitOfWork


def list_canteen_reviews(*, actor) -> list[PublicReview]:
    if getattr(actor, "canteen_id", None) is None:
        raise ForbiddenDomainException("Canteen assignment is required.")
    return list(
        PublicReview.objects.filter(
            tenant_id=actor.tenant_id,
            canteen_id=actor.canteen_id,
        ).order_by("-created_at")
    )


def reply_review(*, actor, review_id: UUID, admin_reply: str) -> PublicReview:
    """Post a single-thread admin reply (max 500 chars; 409 ALREADY_ANSWERED if already replied)."""
    if getattr(actor, "canteen_id", None) is None:
        raise ForbiddenDomainException("Canteen assignment is required.")

    cleaned_reply = (admin_reply or "").strip()
    if not cleaned_reply or len(cleaned_reply) > 500:
        raise ValidationDomainException(
            "admin_reply must be between 1 and 500 characters.",
            code="INVALID_REPLY",
        )

    with DjangoUnitOfWork():
        review = (
            PublicReview.objects.select_for_update()
            .filter(
                id=review_id,
                tenant_id=actor.tenant_id,
                canteen_id=actor.canteen_id,
            )
            .first()
        )
        if review is None:
            raise NotFoundDomainException("Review not found in your canteen.", code="REVIEW_NOT_FOUND")

        if review.admin_reply is not None:
            raise ConflictDomainException(
                "This review has already been answered.",
                code="ALREADY_ANSWERED",
            )

        review.admin_reply = cleaned_reply
        review.replied_by = actor.id
        review.replied_at = timezone.now()
        review.save(update_fields=["admin_reply", "replied_by", "replied_at"])
        return review
