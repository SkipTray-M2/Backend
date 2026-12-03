"""Canteen Admin Review Reply & No-Show Strike views."""

from __future__ import annotations

from uuid import UUID

from rest_framework import serializers, status
from rest_framework.response import Response

from application.orders.mark_no_show import mark_no_show
from application.reviews.reply_review import list_canteen_reviews, reply_review
from infrastructure.persistence.canteen_admin_repositories import (
    DjangoCanteenOrderNoShowRepository,
    DjangoCanteenReviewRepository,
)
from infrastructure.persistence.uow import DjangoUnitOfWork
from interface.v1.canteen_admin import CanteenAdminAPIView


class ReplyReviewSerializer(serializers.Serializer):
    admin_reply = serializers.CharField(max_length=500)


class MarkNoShowSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")


def _serialize_review(r) -> dict:
    return {
        "id": str(r.id),
        "canteen_id": str(r.canteen_id),
        "order_id": str(r.order_id),
        "reviewer_id": str(r.reviewer_id),
        "rating": r.rating,
        "comment": r.comment,
        "admin_reply": r.admin_reply,
        "replied_at": r.replied_at.isoformat() if r.replied_at else None,
        "created_at": r.created_at.isoformat() if r.created_at else None,
    }


class CanteenReviewListView(CanteenAdminAPIView):
    def get(self, request):
        reviews = list_canteen_reviews(
            actor=request.user,
            review_repo=DjangoCanteenReviewRepository(),
        )
        return Response({"reviews": [_serialize_review(r) for r in reviews]}, status=status.HTTP_200_OK)


class ReplyReviewView(CanteenAdminAPIView):
    def post(self, request, review_id: str):
        serializer = ReplyReviewSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        review = reply_review(
            actor=request.user,
            review_id=UUID(review_id),
            admin_reply=serializer.validated_data["admin_reply"],
            review_repo=DjangoCanteenReviewRepository(),
            uow=DjangoUnitOfWork(),
        )
        return Response(_serialize_review(review), status=status.HTTP_200_OK)


class MarkOrderNoShowView(CanteenAdminAPIView):
    def post(self, request, order_id: str):
        serializer = MarkNoShowSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        result = mark_no_show(
            actor=request.user,
            order_id=UUID(order_id),
            order_repo=DjangoCanteenOrderNoShowRepository(),
            uow=DjangoUnitOfWork(),
            reason=serializer.validated_data.get("reason", ""),
        )
        return Response(
            {
                "order_id": str(result["order_id"]),
                "status": result["status"],
                "user_id": str(result["user_id"]),
                "strike_count": result["strike_count"],
                "suspended_until": result["suspended_until"].isoformat() if result["suspended_until"] else None,
            },
            status=status.HTTP_200_OK,
        )
