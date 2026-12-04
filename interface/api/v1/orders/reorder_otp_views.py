"""Consumer Pickup OTP views (PRD 1B — Dev 2)."""

from __future__ import annotations

from rest_framework import status
from rest_framework.response import Response

from interface.v1.container import build_use_cases
from interface.v1.views import BaseConsumerAPIView, _client_ip, _parse_uuid


class RequestCollectionOTPView(BaseConsumerAPIView):
    """POST /api/v1/orders/{order_id}/request-otp."""

    def post(self, request, order_id: str):
        uc = build_use_cases()["request_collection_otp"]
        data = uc.execute(
            tenant_id=request.tenant.id,
            user_id=request.user.id,
            order_id=_parse_uuid(order_id, "order_id"),
            ip_address=_client_ip(request),
        )
        return Response(data, status=status.HTTP_200_OK)
