"""DRF APIViews for PRD 1B Review Submission and PRD 3B Admin Review Replies."""

from __future__ import annotations

from uuid import UUID

from rest_framework import serializers, status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from application.canteens.admin_menu import AdminActor
from application.reviews.submit_review import (
    ReviewInputItem,
    SubmitOrderReviewsCommand,
)
from domain.common.exceptions import ForbiddenDomainException, ValidationDomainException
from infrastructure.auth.authentication import SupabaseJWTAuthentication
from infrastructure.auth.permissions import IsCanteenAdmin, IsStudentOrTeacher
from interface.v1.container import (
    build_prd1b_engagement_use_cases,
    build_prd3b_admin_ops_use_cases,
)
from interface.v1.exceptions import v1_exception_handler


def _parse_uuid(raw: UUID | str, field_name: str) -> UUID:
    if isinstance(raw, UUID):
        return raw
    try:
        return UUID(str(raw).strip())
    except (TypeError, ValueError) as exc:
        raise ValidationDomainException(
            f"Invalid UUID for '{field_name}'.", code="INVALID_UUID"
        ) from exc


def _extract_admin_actor(request: Request) -> AdminActor:
    user = request.user
    tenant = getattr(request, "tenant", None)
    raw_tenant_id = getattr(tenant, "id", None) or getattr(user, "tenant_id", None)
    raw_user_id = getattr(user, "id", None)
    if raw_user_id is None or raw_tenant_id is None:
        raise ForbiddenDomainException("Missing tenant or user context.")
    raw_canteen_id = getattr(user, "canteen_id", None)
    return AdminActor(
        user_id=_parse_uuid(raw_user_id, "user_id"),
        tenant_id=_parse_uuid(raw_tenant_id, "tenant_id"),
        canteen_id=(
            _parse_uuid(raw_canteen_id, "canteen_id")
            if raw_canteen_id is not None
            else None
        ),
        role=str(getattr(user, "role", "")),
    )


class ReviewEntrySerializer(serializers.Serializer):
    menu_item_id = serializers.UUIDField(required=True)
    rating = serializers.IntegerField(required=True)
    feedback_text = serializers.CharField(
        required=False, allow_null=True, allow_blank=True, default=None
    )


class SubmitReviewsSerializer(serializers.Serializer):
    order_id = serializers.UUIDField(required=True)
    reviews = ReviewEntrySerializer(many=True, allow_empty=False)


class ReplyReviewSerializer(serializers.Serializer):
    admin_reply = serializers.CharField(required=True, allow_blank=True)


class SubmitReviewsView(APIView):
    """GET /api/v1/reviews/ (CANTEEN_ADMIN) & POST /api/v1/reviews/ (STUDENT/TEACHER)."""

    authentication_classes = (SupabaseJWTAuthentication,)

    def get_permissions(self):
        if self.request.method == "GET":
            return [IsCanteenAdmin()]
        return [IsStudentOrTeacher()]

    def get_exception_handler(self):
        return v1_exception_handler

    def dispatch(self, request, *args, **kwargs):
        try:
            return super().dispatch(request, *args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            return v1_exception_handler(exc, {"view": self, "request": request})

    def get(self, request: Request) -> Response:
        raw_unanswered = (
            request.query_params.get("unanswered_only", "false").strip().lower()
        )
        unanswered_only = raw_unanswered in {"true", "1", "yes"}
        reviews = build_prd3b_admin_ops_use_cases()["list_reviews"].execute(
            actor=_extract_admin_actor(request),
            unanswered_only=unanswered_only,
        )
        return Response(
            {
                "results": [
                    {
                        "id": str(r.id),
                        "canteen_id": str(r.canteen_id),
                        "order_id": str(r.order_id),
                        "menu_item_id": str(r.menu_item_id),
                        "user_id": str(r.user_id),
                        "rating": r.rating,
                        "feedback_text": r.feedback_text,
                        "admin_reply": r.admin_reply,
                        "created_at": r.created_at.isoformat()
                        if r.created_at
                        else None,
                    }
                    for r in reviews
                ]
            },
            status=status.HTTP_200_OK,
        )

    def post(self, request: Request) -> Response:
        serializer = SubmitReviewsSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        cmd = SubmitOrderReviewsCommand(
            order_id=data["order_id"],
            user_id=_parse_uuid(request.user.id, "user_id"),
            tenant_id=_parse_uuid(request.user.tenant_id, "tenant_id"),
            reviews=[
                ReviewInputItem(
                    menu_item_id=r["menu_item_id"],
                    rating=r["rating"],
                    feedback_text=r.get("feedback_text"),
                )
                for r in data["reviews"]
            ],
        )
        created = build_prd1b_engagement_use_cases()["submit_reviews"].execute(cmd)
        return Response(
            {
                "results": [
                    {
                        "id": str(r.id),
                        "order_id": str(r.order_id),
                        "menu_item_id": str(r.menu_item_id),
                        "rating": r.rating,
                        "feedback_text": r.feedback_text,
                        "admin_reply": r.admin_reply,
                        "created_at": r.created_at.isoformat()
                        if r.created_at
                        else None,
                    }
                    for r in created
                ]
            },
            status=status.HTTP_201_CREATED,
        )


class ReplyReviewView(APIView):
    """POST /api/v1/reviews/{review_id}/reply"""

    authentication_classes = (SupabaseJWTAuthentication,)
    permission_classes = (IsCanteenAdmin,)

    def get_exception_handler(self):
        return v1_exception_handler

    def dispatch(self, request, *args, **kwargs):
        try:
            return super().dispatch(request, *args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            return v1_exception_handler(exc, {"view": self, "request": request})

    def post(self, request: Request, review_id: str) -> Response:
        serializer = ReplyReviewSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        updated = build_prd3b_admin_ops_use_cases()["reply_review"].execute(
            actor=_extract_admin_actor(request),
            review_id=_parse_uuid(review_id, "review_id"),
            admin_reply=serializer.validated_data["admin_reply"],
        )
        return Response(
            {
                "id": str(updated.id),
                "order_id": str(updated.order_id),
                "menu_item_id": str(updated.menu_item_id),
                "rating": updated.rating,
                "feedback_text": updated.feedback_text,
                "admin_reply": updated.admin_reply,
                "created_at": updated.created_at.isoformat()
                if updated.created_at
                else None,
            },
            status=status.HTTP_200_OK,
        )
