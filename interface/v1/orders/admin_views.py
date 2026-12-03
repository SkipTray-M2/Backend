"""DRF APIView for PRD 3B Order No-Show Transition (/api/v1/orders/{id}/no-show)."""

from __future__ import annotations

from rest_framework import status
from rest_framework.request import Request
from rest_framework.response import Response

from interface.v1.canteens.admin_views import (
    BaseCanteenAdminAPIView,
    _parse_uuid,
    extract_admin_actor,
)
from interface.v1.container import build_prd3b_admin_ops_use_cases


class MarkOrderNoShowView(BaseCanteenAdminAPIView):
    """POST /api/v1/orders/{order_id}/no-show"""

    def post(self, request: Request, order_id: str) -> Response:
        res = build_prd3b_admin_ops_use_cases()["mark_no_show"].execute(
            actor=extract_admin_actor(request),
            order_id=_parse_uuid(order_id, "order_id"),
        )
        return Response(
            {
                "order_id": str(res.order_id),
                "status": res.status,
                "student_id": str(res.student_id),
                "strikes_before": res.strikes_before,
                "strikes_after": res.strikes_after,
                "suspended_until_after": (
                    res.suspended_until_after.isoformat()
                    if res.suspended_until_after is not None
                    else None
                ),
            },
            status=status.HTTP_200_OK,
        )
