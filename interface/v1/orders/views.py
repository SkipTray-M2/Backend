"""Order placement view with paid-canteen payment intent guard (BE1 asg - 4)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from django.db import DatabaseError, connection
from rest_framework import status
from rest_framework.response import Response

from application.orders.consumer_use_cases import OrderItemInput, PlaceOrderCommand
from domain.payments.entities import PaymentStatus
from infrastructure.auth.permissions import (
    HasCompletedPasswordSetup,
    IsStudentOrTeacher,
    ResolveTenantPermission,
)
from infrastructure.persistence.payment_models import PaymentIntentModel
from interface.v1.container import build_use_cases
from interface.v1.serializers import PlaceOrderSerializer
from interface.v1.views import _BaseV1APIView

PAYMENT_REQUIRED_STATUS = 402
PAYMENT_REQUIRED_BODY = {
    "code": "PAYMENT_REQUIRED",
    "detail": "Confirmed payment intent required for this canteen.",
}


def is_paid_canteen(tenant_id: UUID, canteen_id: UUID) -> bool:
    """Return True if the target canteen requires confirmed digital payment."""
    try:
        with connection.cursor() as cursor:
            columns = {
                col.name
                for col in connection.introspection.get_table_description(cursor, "canteens")
            }
            if "is_paid_canteen" not in columns:
                return False
            db_canteen_id = (
                canteen_id.hex if connection.vendor == "sqlite" else str(canteen_id)
            )
            db_tenant_id = (
                tenant_id.hex if connection.vendor == "sqlite" else str(tenant_id)
            )
            cursor.execute(
                "SELECT is_paid_canteen FROM canteens WHERE id = %s AND tenant_id = %s",
                [db_canteen_id, db_tenant_id],
            )
            row = cursor.fetchone()
    except DatabaseError:
        return False

    if not row:
        return False
    return bool(row[0])


def has_confirmed_payment_intent(
    *,
    tenant_id: UUID,
    user_id: UUID,
    canteen_id: UUID,
    payment_intent_id: Any,
) -> bool:
    """Verify a CONFIRMED payment intent owned by user_id for the canteen and tenant."""
    if payment_intent_id is None or str(payment_intent_id).strip() == "":
        return False
    try:
        intent_uuid = UUID(str(payment_intent_id).strip())
    except ValueError:
        return False

    return PaymentIntentModel.objects.filter(
        id=intent_uuid,
        tenant_id=tenant_id,
        user_id=user_id,
        canteen_id=canteen_id,
        status=PaymentStatus.CONFIRMED.value,
    ).exists()


class OrderPlaceView(_BaseV1APIView):
    """POST /api/v1/orders/ — enforces paid-canteen payment guard before order creation."""

    permission_classes = [
        ResolveTenantPermission,
        HasCompletedPasswordSetup,
        IsStudentOrTeacher,
    ]

    def post(self, request) -> Response:
        serializer = PlaceOrderSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        v = serializer.validated_data

        if is_paid_canteen(request.tenant.id, v["canteen_id"]):
            payment_intent_id = request.data.get("payment_intent_id")
            if not has_confirmed_payment_intent(
                tenant_id=request.tenant.id,
                user_id=request.user.id,
                canteen_id=v["canteen_id"],
                payment_intent_id=payment_intent_id,
            ):
                return Response(PAYMENT_REQUIRED_BODY, status=PAYMENT_REQUIRED_STATUS)

        uc = build_use_cases()["place_order"]
        created = uc.execute(
            PlaceOrderCommand(
                tenant_id=request.tenant.id,
                user_id=request.user.id,
                canteen_id=v["canteen_id"],
                pickup_time=v["pickup_time"],
                requested_pickup_time=v["requested_pickup_time"] or v["pickup_time"],
                is_takeaway=v["is_takeaway"],
                idempotency_key=v["idempotency_key"],
                items=[
                    OrderItemInput(menu_item_id=it["menu_item_id"], quantity=it["quantity"])
                    for it in v["items"]
                ],
            )
        )
        return Response(created, status=status.HTTP_201_CREATED)
