"""Application use case for PRD 1B consumer item review submission."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from application.common.uow import UnitOfWork
from domain.common.exceptions import (
    DomainException,
    ForbiddenDomainException,
    NotFoundDomainException,
    ValidationDomainException,
)
from domain.reviews.review_rules import (
    ReviewAlreadyExistsException,
    ValidatedReviewInput,
    validate_review_entry,
)


@dataclass(frozen=True)
class ReviewOrderInfo:
    id: UUID
    tenant_id: UUID
    user_id: UUID
    status: str
    menu_item_ids: frozenset[UUID]


@dataclass(frozen=True)
class ItemReviewDTO:
    id: UUID
    order_id: UUID
    menu_item_id: UUID
    rating: int
    feedback_text: str | None
    admin_reply: str | None
    created_at: datetime


@dataclass(frozen=True)
class ReviewInputItem:
    menu_item_id: UUID
    rating: int
    feedback_text: str | None = None


@dataclass(frozen=True)
class SubmitOrderReviewsCommand:
    order_id: UUID
    user_id: UUID
    tenant_id: UUID
    reviews: list[ReviewInputItem]


class ItemReviewRepository(Protocol):
    def get_order_for_review(self, order_id: UUID) -> ReviewOrderInfo | None: ...

    def existing_reviewed_item_ids(
        self, *, order_id: UUID, menu_item_ids: list[UUID]
    ) -> set[UUID]: ...

    def create_reviews(
        self,
        *,
        tenant_id: UUID,
        order_id: UUID,
        user_id: UUID,
        entries: list[ValidatedReviewInput],
    ) -> list[ItemReviewDTO]: ...


class SubmitOrderReviews:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        repo: ItemReviewRepository,
    ) -> None:
        self._uow_factory = uow_factory
        self._repo = repo

    def execute(self, cmd: SubmitOrderReviewsCommand) -> list[ItemReviewDTO]:
        if not cmd.reviews:
            raise ValidationDomainException(
                "At least one item review is required.",
                code="EMPTY_REVIEWS",
            )

        validated: list[ValidatedReviewInput] = []
        seen_item_ids: set[UUID] = set()
        for entry in cmd.reviews:
            if entry.menu_item_id in seen_item_ids:
                raise ValidationDomainException(
                    "Duplicate menu_item_id in review payload.",
                    code="DUPLICATE_REVIEW_ITEM",
                )
            seen_item_ids.add(entry.menu_item_id)
            validated.append(
                validate_review_entry(
                    menu_item_id=entry.menu_item_id,
                    rating=entry.rating,
                    feedback_text=entry.feedback_text,
                )
            )

        with self._uow_factory():
            order = self._repo.get_order_for_review(cmd.order_id)
            if order is None:
                raise NotFoundDomainException(
                    "Order not found.", code="ORDER_NOT_FOUND"
                )
            if order.user_id != cmd.user_id or order.tenant_id != cmd.tenant_id:
                raise ForbiddenDomainException(
                    "You can only review items from your own orders."
                )
            if order.status != "COLLECTED":
                raise DomainException(
                    "Only COLLECTED orders can be reviewed.",
                    code="ORDER_NOT_COLLECTED",
                    http_status=409,
                )

            invalid_items = seen_item_ids - order.menu_item_ids
            if invalid_items:
                raise ValidationDomainException(
                    "All reviewed items must belong to the specified order.",
                    code="INVALID_REVIEW_ITEM",
                )

            already = self._repo.existing_reviewed_item_ids(
                order_id=cmd.order_id,
                menu_item_ids=list(seen_item_ids),
            )
            if already:
                raise ReviewAlreadyExistsException()

            return self._repo.create_reviews(
                tenant_id=cmd.tenant_id,
                order_id=cmd.order_id,
                user_id=cmd.user_id,
                entries=validated,
            )
