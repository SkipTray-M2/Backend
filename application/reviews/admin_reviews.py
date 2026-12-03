"""Application use cases for PRD 3B Canteen Admin Review Listing & Single-Reply."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from application.canteens.admin_menu import AdminActor
from application.common.uow import UnitOfWork
from domain.common.exceptions import ForbiddenDomainException, NotFoundDomainException
from domain.reviews.review_rules import validate_admin_reply


@dataclass(frozen=True)
class AdminReviewRecord:
    id: UUID
    tenant_id: UUID
    canteen_id: UUID
    order_id: UUID
    menu_item_id: UUID
    user_id: UUID
    rating: int
    feedback_text: str | None
    admin_reply: str | None
    created_at: datetime


class AdminReviewRepository(Protocol):
    def list_canteen_reviews(
        self, *, tenant_id: UUID, canteen_id: UUID, unanswered_only: bool
    ) -> list[AdminReviewRecord]: ...

    def get_review_for_update(self, review_id: UUID) -> AdminReviewRecord | None: ...

    def save_admin_reply(
        self, *, review_id: UUID, admin_reply: str
    ) -> AdminReviewRecord: ...


def _assert_canteen_admin(actor: AdminActor) -> UUID:
    if actor.role != "CANTEEN_ADMIN" or actor.canteen_id is None:
        raise ForbiddenDomainException(
            "Only an assigned CANTEEN_ADMIN can access canteen reviews."
        )
    return actor.canteen_id


class ListCanteenReviews:
    def __init__(self, repo: AdminReviewRepository) -> None:
        self._repo = repo

    def execute(
        self, *, actor: AdminActor, unanswered_only: bool = False
    ) -> list[AdminReviewRecord]:
        canteen_id = _assert_canteen_admin(actor)
        return self._repo.list_canteen_reviews(
            tenant_id=actor.tenant_id,
            canteen_id=canteen_id,
            unanswered_only=unanswered_only,
        )


class ReplyToItemReview:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        repo: AdminReviewRepository,
    ) -> None:
        self._uow_factory = uow_factory
        self._repo = repo

    def execute(
        self, *, actor: AdminActor, review_id: UUID, admin_reply: str
    ) -> AdminReviewRecord:
        canteen_id = _assert_canteen_admin(actor)
        with self._uow_factory():
            review = self._repo.get_review_for_update(review_id)
            if review is None:
                raise NotFoundDomainException(
                    "Review not found.", code="REVIEW_NOT_FOUND"
                )
            if review.tenant_id != actor.tenant_id or review.canteen_id != canteen_id:
                raise ForbiddenDomainException(
                    "You cannot reply to reviews for another canteen."
                )

            cleaned_reply = validate_admin_reply(
                existing_reply=review.admin_reply,
                reply_text=admin_reply,
            )
            return self._repo.save_admin_reply(
                review_id=review.id,
                admin_reply=cleaned_reply,
            )
