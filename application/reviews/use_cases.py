"""Consumer and Canteen Admin review use cases (PRD 1B & PRD 3B)."""

from __future__ import annotations

from typing import Any, Callable
from uuid import UUID

from application.common.uow import UnitOfWork
from application.ports import OrderRepository, ReviewRepository
from domain.common.exceptions import (
    DuplicateReviewException,
    ForbiddenDomainException,
    NotFoundDomainException,
    ValidationDomainException,
)
from domain.reviews.entities import (
    ItemReviewEntity,
    validate_admin_reply,
    validate_review_eligibility,
)


class SubmitItemReviewsUseCase:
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
            raise ValidationDomainException("At least one review item is required.", code="EMPTY_REVIEWS")

        with self._uow_factory():
            order = self._order_repo.get_order_by_id(order_id)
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

                entity = ItemReviewEntity(
                    menu_item_id=mid,
                    rating=int(entry["rating"]),
                    feedback_text=str(entry.get("feedback_text") or ""),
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


class ListCanteenReviewsUseCase:
    def __init__(self, review_repo: ReviewRepository) -> None:
        self._review_repo = review_repo

    def execute(self, *, canteen_id: UUID, unanswered_only: bool = False) -> list[dict[str, Any]]:
        return self._review_repo.list_reviews_for_canteen(
            canteen_id=canteen_id,
            unanswered_only=unanswered_only,
        )


class ReplyToItemReviewUseCase:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        review_repo: ReviewRepository,
    ) -> None:
        self._uow_factory = uow_factory
        self._review_repo = review_repo

    def execute(
        self,
        *,
        actor_canteen_id: UUID,
        review_id: UUID,
        admin_reply: str,
        tenant_id: UUID | None = None,
    ) -> dict[str, Any]:
        with self._uow_factory():
            review = self._review_repo.get_review_by_id(review_id)
            if review is None:
                raise NotFoundDomainException("Review not found.", code="REVIEW_NOT_FOUND")
            if tenant_id is not None and review["tenant_id"] != tenant_id:
                raise ForbiddenDomainException("Cannot reply to a review belonging to another university.")
            if review["canteen_id"] != actor_canteen_id:
                raise ForbiddenDomainException("Cannot reply to a review belonging to another canteen.")

            cleaned_reply = validate_admin_reply(
                existing_reply=review.get("admin_reply"),
                admin_reply=admin_reply,
            )
            return self._review_repo.save_admin_reply(
                review_id=review_id,
                admin_reply=cleaned_reply,
            )
