"""DRF APIViews for PRD 1B Consumer Canteen Slots & Live Queue Status."""

from __future__ import annotations

from datetime import date
from uuid import UUID

from rest_framework import status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from domain.common.exceptions import ValidationDomainException
from infrastructure.auth.authentication import SupabaseJWTAuthentication
from infrastructure.auth.permissions import IsStudentOrTeacher
from interface.v1.container import build_prd1b_scheduling_use_cases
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


def _parse_optional_date(raw: str | None) -> date | None:
    if raw is None or not raw.strip():
        return None
    try:
        return date.fromisoformat(raw.strip())
    except ValueError as exc:
        raise ValidationDomainException(
            "Invalid date format; expected YYYY-MM-DD.",
            code="INVALID_DATE",
        ) from exc


def _parse_optional_int(raw: str | None, field_name: str) -> int | None:
    if raw is None or not raw.strip():
        return None
    try:
        return int(raw.strip())
    except ValueError as exc:
        raise ValidationDomainException(
            f"Invalid integer for '{field_name}'.",
            code="INVALID_INTEGER",
        ) from exc


class BaseConsumerCanteenAPIView(APIView):
    authentication_classes = (SupabaseJWTAuthentication,)
    permission_classes = (IsStudentOrTeacher,)

    def get_exception_handler(self):
        return v1_exception_handler

    def dispatch(self, request, *args, **kwargs):
        try:
            return super().dispatch(request, *args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            return v1_exception_handler(exc, {"view": self, "request": request})


class CanteenSlotsView(BaseConsumerCanteenAPIView):
    """GET /api/v1/canteens/{canteen_id}/slots?prep_minutes=12&date=YYYY-MM-DD"""

    def get(self, request: Request, canteen_id: str) -> Response:
        parsed_canteen_id = _parse_uuid(canteen_id, "canteen_id")
        target_date = _parse_optional_date(request.query_params.get("date"))
        prep_minutes = _parse_optional_int(
            request.query_params.get("prep_minutes"), "prep_minutes"
        )
        tenant_id = _parse_uuid(request.user.tenant_id, "tenant_id")

        res = build_prd1b_scheduling_use_cases()["get_slots"].execute(
            canteen_id=parsed_canteen_id,
            actor_tenant_id=tenant_id,
            prep_minutes=prep_minutes,
            target_date=target_date,
        )
        return Response(
            {
                "canteen_id": str(res.canteen_id),
                "date": res.date.isoformat(),
                "prep_minutes": res.prep_minutes,
                "next_feasible_slot": res.next_feasible_slot,
                "slots": [
                    {
                        "label": s.label,
                        "start_time": s.start_time,
                        "end_time": s.end_time,
                        "is_available": s.is_available,
                        "reason_code": s.reason_code,
                        "remaining_capacity": s.remaining_capacity,
                    }
                    for s in res.slots
                ],
            },
            status=status.HTTP_200_OK,
        )


class CanteenQueueStatusView(BaseConsumerCanteenAPIView):
    """GET /api/v1/canteens/{canteen_id}/queue-status"""

    def get(self, request: Request, canteen_id: str) -> Response:
        parsed_canteen_id = _parse_uuid(canteen_id, "canteen_id")
        tenant_id = _parse_uuid(request.user.tenant_id, "tenant_id")

        res = build_prd1b_scheduling_use_cases()["get_queue_status"].execute(
            canteen_id=parsed_canteen_id,
            actor_tenant_id=tenant_id,
        )
        return Response(
            {
                "canteen_id": str(parsed_canteen_id),
                "active_orders": res.active_orders,
                "estimated_wait_minutes": res.estimated_wait_minutes,
                "delay_minutes": res.delay_minutes,
            },
            status=status.HTTP_200_OK,
        )
