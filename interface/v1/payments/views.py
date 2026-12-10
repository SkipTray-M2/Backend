"""Authenticated Zoho payment-intent creation endpoint."""

from __future__ import annotations

from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle

from application.payments.create_intent import (
    CreatePaymentIntentCommand,
    PaymentIntentItemInput,
)
from interface.v1.container import build_payment_use_cases
from infrastructure.auth.permissions import (
    HasCompletedPasswordSetup,
    IsStudentOrTeacher,
    ResolveTenantPermission,
)
from interface.v1.payments.admin_views import TenantPaymentIntentListView
from interface.v1.payments.serializers import CreatePaymentIntentSerializer


class PaymentIntentCollectionView(TenantPaymentIntentListView):
    """GET tenant ledger and POST a consumer payment-intent checkout."""

    throttle_scope = "payment"

    def get_throttles(self):
        if self.request.method == "POST":
            return [ScopedRateThrottle()]
        self.throttle_scope = None
        return super().get_throttles()

    def get_permissions(self):
        if self.request.method == "POST":
            permission_classes = [
                IsAuthenticated,
                ResolveTenantPermission,
                HasCompletedPasswordSetup,
                IsStudentOrTeacher,
            ]
            return [permission() for permission in permission_classes]
        return super().get_permissions()

    def post(self, request):
        idempotency_key = request.headers.get("Idempotency-Key", "")
        serializer = CreatePaymentIntentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        validated = serializer.validated_data

        use_case = build_payment_use_cases()["create_payment_intent"]
        result = use_case.execute(
            CreatePaymentIntentCommand(
                tenant_id=request.tenant.id,
                user_id=request.user.id,
                canteen_id=validated["canteen_id"],
                pickup_slot=validated["pickup_slot"],
                idempotency_key=idempotency_key,
                items=[
                    PaymentIntentItemInput(
                        menu_item_id=item["menu_item_id"],
                        quantity=item["quantity"],
                    )
                    for item in validated["items"]
                ],
            )
        )
        response_data = {
            key: result[key]
            for key in (
                "intent_id",
                "provider",
                "currency",
                "subtotal_paise",
                "gst_rate_percent",
                "gst_amount_paise",
                "is_tax_inclusive",
                "amount_paise",
                "status",
                "upi_uri",
                "payment_url",
                "expires_at",
            )
        }
        response_status = (
            status.HTTP_200_OK if result["is_replay"] else status.HTTP_201_CREATED
        )
        return Response(response_data, status=response_status)
