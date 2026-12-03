"""Post-collection consumer item review submission use case (PRD 1B — Dev 2)."""

from __future__ import annotations

from typing import Any, Callable
from uuid import UUID

from application.common.uow import UnitOfWork
from application.ports import OrderRepository, ReviewRepository
from domain.common.exceptions import (
    DuplicateReviewException,
    NotFoundDomainException,
    ValidationDomainException,
)
from domain.reviews.entities import ItemReviewEntity, validate_review_eligibility

__all__ = ["SubmitItemReviewsUseCase"]


class SubmitItemReviewsUseCase:
    """Validate and persist post-collection item reviews inside a locked Unit of Work."""

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        order_repo: OrderRepository,
        review_repo: ReviewRepository,
    ) -> None:
        self._uow_factory = uow_factory
        self._order_repo = order_repo
        self._review_repo = review_repo

    def execute(
        self,
        *,
        tenant_id: UUID,
        user_id: UUID,
        order_id: UUID,
        reviews: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        if not reviews:
            raise ValidationDomainException(
                "At least one review item is required.",
                code="EMPTY_REVIEWS",
            )

        with self._uow_factory():
            # Lock the parent order row so concurrent review submissions serialize safely.
            order = self._order_repo.get_order_by_id(order_id, for_update=True)
            if order is None or order["tenant_id"] != tenant_id:
                raise NotFoundDomainException("Order not found.", code="ORDER_NOT_FOUND")

            validate_review_eligibility(
                order_status=order["status"],
                order_user_id=order["user_id"],
                actor_user_id=user_id,
            )

            order_item_ids = {it["menu_item_id"] for it in order.get("items", [])}
            already_reviewed = self._review_repo.existing_review_item_ids(order_id=order_id)

            seen_in_payload: set[UUID] = set()
            validated_payload: list[dict[str, Any]] = []
            for entry in reviews:
                mid = entry["menu_item_id"]
                if mid not in order_item_ids:
                    raise ValidationDomainException(
                        f"Menu item {mid} was not part of order {order_id}.",
                        code="ITEM_NOT_IN_ORDER",
                    )
                if mid in already_reviewed or mid in seen_in_payload:
                    raise DuplicateReviewException()
                seen_in_payload.add(mid)

                raw_rating = entry.get("rating")
                if isinstance(raw_rating, bool) or not isinstance(raw_rating, int):
                    raise ValidationDomainException(
                        "Rating must be an integer between 1 and 5.",
                        code="INVALID_RATING",
                    )

                raw_feedback = entry.get("feedback_text")
                if raw_feedback is not None and not isinstance(raw_feedback, str):
                    raise ValidationDomainException(
                        "Feedback text must be a string.",
                        code="INVALID_FEEDBACK",
                    )

                entity = ItemReviewEntity(
                    menu_item_id=mid,
                    rating=raw_rating,
                    feedback_text=raw_feedback or "",
                )
                validated_payload.append(
                    {
                        "menu_item_id": entity.menu_item_id,
                        "rating": entity.rating,
                        "feedback_text": entity.feedback_text,
                    }
                )

            return self._review_repo.create_reviews(
                tenant_id=tenant_id,
                canteen_id=order["canteen_id"],
                order_id=order_id,
                user_id=user_id,
                reviews=validated_payload,
            )
