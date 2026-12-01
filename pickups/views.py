from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from pickups.permissions import IsCanteenCounterOperator, IsOrderOwner
from pickups.serializers import (
    IssuePickupTokenRequestSerializer,
    PickupTokenSerializer,
    VerifyPickupTokenRequestSerializer,
)
from pickups.services import (
    get_canteen_pickup_queue,
    get_student_pickup_token,
    issue_pickup_token,
    verify_pickup_token,
)


class IssuePickupTokenView(APIView):
    permission_classes = [IsAuthenticated, IsCanteenCounterOperator]

    def post(self, request, order_id):
        req_serializer = IssuePickupTokenRequestSerializer(data=request.data or {})
        req_serializer.is_valid(raise_exception=True)

        token = issue_pickup_token(
            actor=request.user,
            order_id=order_id,
            ttl_minutes=req_serializer.validated_data.get("ttl_minutes", 30),
            tenant=getattr(request, "tenant", None),
        )
        return Response(PickupTokenSerializer(token).data, status=status.HTTP_201_CREATED)


class StudentPickupTokenView(APIView):
    permission_classes = [IsAuthenticated, IsOrderOwner]

    def get(self, request, order_id):
        token = get_student_pickup_token(
            actor=request.user,
            order_id=order_id,
            tenant=getattr(request, "tenant", None),
        )
        return Response(PickupTokenSerializer(token).data, status=status.HTTP_200_OK)


class VerifyPickupTokenView(APIView):
    permission_classes = [IsAuthenticated, IsCanteenCounterOperator]

    def post(self, request):
        req_serializer = VerifyPickupTokenRequestSerializer(data=request.data)
        req_serializer.is_valid(raise_exception=True)

        token = verify_pickup_token(
            actor=request.user,
            canteen_id=req_serializer.validated_data["canteen_id"],
            otp_code=req_serializer.validated_data.get("otp_code", ""),
            qr_payload=req_serializer.validated_data.get("qr_payload", ""),
            tenant=getattr(request, "tenant", None),
        )
        return Response(PickupTokenSerializer(token).data, status=status.HTTP_200_OK)


class CanteenPickupQueueView(APIView):
    permission_classes = [IsAuthenticated, IsCanteenCounterOperator]

    def get(self, request, canteen_id):
        tokens = get_canteen_pickup_queue(
            actor=request.user,
            canteen_id=canteen_id,
            tenant=getattr(request, "tenant", None),
        )
        return Response(PickupTokenSerializer(tokens, many=True).data, status=status.HTTP_200_OK)