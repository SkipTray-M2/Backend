from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from domain.common.exceptions import DomainException
from domain.pickups.policies import PickupActor
from interface.v1.container import build_pickup_use_cases
from pickups.permissions import IsCanteenCounterOperator, IsOrderOwner
from pickups.serializers import (
    IssuePickupTokenRequestSerializer,
    PickupTokenSerializer,
    VerifyPickupTokenRequestSerializer,
)


def _to_pickup_actor(user) -> PickupActor:
    return PickupActor(
        id=user.id,
        role=getattr(user, "role", ""),
        is_authenticated=bool(getattr(user, "is_authenticated", False)),
        is_active=bool(getattr(user, "is_active", False)),
        tenant_id=getattr(user, "tenant_id", None),
        canteen_id=getattr(user, "canteen_id", None),
        suspended_until=getattr(user, "suspended_until", None),
    )


class _PickupBaseAPIView(APIView):
    def handle_exception(self, exc):
        if isinstance(exc, DomainException):
            return Response({"error": exc.message, "code": exc.code, **exc.extra}, status=exc.http_status)
        return super().handle_exception(exc)


class IssuePickupTokenView(_PickupBaseAPIView):
    permission_classes = [IsAuthenticated, IsCanteenCounterOperator]

    def post(self, request, order_id):
        req_serializer = IssuePickupTokenRequestSerializer(data=request.data or {})
        req_serializer.is_valid(raise_exception=True)

        use_case = build_pickup_use_cases()["issue_pickup_token"]
        request_tenant = getattr(request, "tenant", None)
        token = use_case.execute(
            actor=_to_pickup_actor(request.user),
            order_id=order_id,
            ttl_minutes=req_serializer.validated_data.get("ttl_minutes", 30),
            request_tenant_id=getattr(request_tenant, "id", None),
        )
        return Response(PickupTokenSerializer(token).data, status=status.HTTP_201_CREATED)


class StudentPickupTokenView(_PickupBaseAPIView):
    permission_classes = [IsAuthenticated, IsOrderOwner]

    def get(self, request, order_id):
        use_case = build_pickup_use_cases()["get_student_pickup_token"]
        request_tenant = getattr(request, "tenant", None)
        token = use_case.execute(
            actor=_to_pickup_actor(request.user),
            order_id=order_id,
            request_tenant_id=getattr(request_tenant, "id", None),
        )
        return Response(PickupTokenSerializer(token).data, status=status.HTTP_200_OK)


class VerifyPickupTokenView(_PickupBaseAPIView):
    permission_classes = [IsAuthenticated, IsCanteenCounterOperator]

    def post(self, request):
        req_serializer = VerifyPickupTokenRequestSerializer(data=request.data)
        req_serializer.is_valid(raise_exception=True)

        use_case = build_pickup_use_cases()["verify_pickup_token"]
        request_tenant = getattr(request, "tenant", None)
        token = use_case.execute(
            actor=_to_pickup_actor(request.user),
            canteen_id=req_serializer.validated_data["canteen_id"],
            otp_code=req_serializer.validated_data.get("otp_code", ""),
            qr_payload=req_serializer.validated_data.get("qr_payload", ""),
            request_tenant_id=getattr(request_tenant, "id", None),
        )
        return Response(PickupTokenSerializer(token).data, status=status.HTTP_200_OK)


class CanteenPickupQueueView(_PickupBaseAPIView):
    permission_classes = [IsAuthenticated, IsCanteenCounterOperator]

    def get(self, request, canteen_id):
        use_case = build_pickup_use_cases()["get_canteen_pickup_queue"]
        request_tenant = getattr(request, "tenant", None)
        tokens = use_case.execute(
            actor=_to_pickup_actor(request.user),
            canteen_id=canteen_id,
            request_tenant_id=getattr(request_tenant, "id", None),
        )
        return Response(PickupTokenSerializer(tokens, many=True).data, status=status.HTTP_200_OK)
