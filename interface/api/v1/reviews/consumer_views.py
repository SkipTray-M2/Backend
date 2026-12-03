"""Consumer post-collection item review views (PRD 1B — Dev 2)."""

from __future__ import annotations

from rest_framework import serializers, status
from rest_framework.response import Response

from interface.v1.container import build_use_cases
from interface.v1.views import BaseConsumerAPIView


class _StrictIntRatingField(serializers.IntegerField):
    """Reject booleans, strings, and floats instead of coercing them to integers."""

    def to_internal_value(self, data):
        if isinstance(data, bool) or not isinstance(data, int):
            self.fail("invalid")
        return super().to_internal_value(data)


class ConsumerSingleItemReviewSerializer(serializers.Serializer):
    menu_item_id = serializers.UUIDField()
    rating = _StrictIntRatingField(min_value=1, max_value=5)
    feedback_text = serializers.CharField(
        max_length=1000,
        required=False,
        allow_blank=True,
        allow_null=True,
        default="",
    )


class ConsumerSubmitReviewsSerializer(serializers.Serializer):
    order_id = serializers.UUIDField()
    reviews = ConsumerSingleItemReviewSerializer(many=True, allow_empty=False)


class ConsumerReviewsView(BaseConsumerAPIView):
    """POST /api/v1/reviews/ for authenticated consumers on COLLECTED orders."""

    def post(self, request):
        serializer = ConsumerSubmitReviewsSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        uc = build_use_cases()["submit_reviews"]
        created = uc.execute(
            tenant_id=request.tenant.id,
            user_id=request.user.id,
            **serializer.validated_data,
        )
        return Response({"results": created}, status=status.HTTP_201_CREATED)
