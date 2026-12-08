"""Thin DRF APIViews for payment intents, status reconciliation, and Zoho webhooks."""

from __future__ import annotations

import os
from typing import Any
from uuid import UUID

from django.conf import settings
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_exempt
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from application.payments.ports import PaymentGatewayPort
from application.payments.use_cases import (
    CreatePaymentIntentCommand,
    CreatePaymentIntentUseCase,
    GetPaymentIntentStatusUseCase,
    PaymentIntentItemInput,
    PromotePaymentIntentToOrderUseCase,
    VerifyZohoWebhookCommand,
    VerifyZohoWebhookUseCase,
    validate_idempotency_key,
)
from domain.common.exceptions import ValidationDomainException
from infrastructure.auth.authentication import SupabaseJWTAuthentication
from infrastructure.auth.permissions import (
    HasCompletedPasswordSetup,
    IsStudentOrTeacher,
    ResolveTenantPermission,
)
from infrastructure.notifications.expo_push_adapter import ExpoPushAdapter
from infrastructure.payments.gateways import ZohoPaymentsAdapter
from infrastructure.payments.repositories import DjangoPaymentIntentRepository
from infrastructure.persistence.repositories import (
    DjangoInventoryRepository,
    DjangoNotificationRepository,
    DjangoOrderRepository,
)
from infrastructure.persistence.uow import DjangoUnitOfWork
from interface.v1.exceptions import v1_exception_handler
from interface.v1.payments.serializers import CreatePaymentIntentSerializer


def build_payment_use_cases(
    *,
    gateway: PaymentGatewayPort | dict[str, PaymentGatewayPort] | None = None,
    uow_factory=DjangoUnitOfWork,
    webhook_secret: str | None = None,
    push_gateway=None,
    hold_ttl_seconds: int | None = None,
) -> dict[str, Any]:
    """Wire payment intent repository, shared order promoter, gateway adapters, and use cases."""
    intent_repo = DjangoPaymentIntentRepository()
    order_repo = DjangoOrderRepository()
    inventory_repo = DjangoInventoryRepository()
    notification_repo = DjangoNotificationRepository()
    pusher = push_gateway or ExpoPushAdapter()

    resolved_gateway: PaymentGatewayPort | dict[str, PaymentGatewayPort] = (
        gateway
        if gateway is not None
        else {
            "ZOHO_PAY": ZohoPaymentsAdapter(),
        }
    )
    resolved_hold_ttl = int(
        hold_ttl_seconds
        if hold_ttl_seconds is not None
        else (getattr(settings, "PAYMENT_HOLD_TTL_SECONDS", 300) or 300)
    )
    resolved_webhook_secret = (
        webhook_secret
        if webhook_secret is not None
        else (
            getattr(settings, "ZOHO_PAY_WEBHOOK_SECRET", "")
            or os.getenv("ZOHO_PAY_WEBHOOK_SECRET", "")
        )
    )

    order_promoter = PromotePaymentIntentToOrderUseCase(
        uow_factory=uow_factory,
        intent_repo=intent_repo,
        order_repo=order_repo,
        inventory_repo=inventory_repo,
        notification_repo=notification_repo,
        push_gateway=pusher,
    )

    return {
        "promote_payment_intent_to_order": order_promoter,
        "create_payment_intent": CreatePaymentIntentUseCase(
            uow_factory,
            intent_repo,
            resolved_gateway,
            hold_ttl_seconds=resolved_hold_ttl,
        ),
        "get_payment_intent_status": GetPaymentIntentStatusUseCase(
            uow_factory,
            intent_repo,
            resolved_gateway,
            order_promoter=order_promoter,
        ),
        "verify_zoho_webhook": VerifyZohoWebhookUseCase(
            uow_factory=uow_factory,
            intent_repo=intent_repo,
            order_promoter=order_promoter,
            webhook_secret=resolved_webhook_secret,
        ),
    }


def _parse_intent_uuid(raw_id: str) -> UUID:
    try:
        return UUID(str(raw_id).strip())
    except ValueError as exc:
        raise ValidationDomainException(
            "Invalid UUID for 'intent_id'.",
            code="INVALID_UUID",
        ) from exc


class _BasePaymentConsumerAPIView(APIView):
    """Shared consumer auth, permissions, and { error, code } error handling."""

    authentication_classes = [SupabaseJWTAuthentication]
    permission_classes = [
        IsAuthenticated,
        ResolveTenantPermission,
        HasCompletedPasswordSetup,
        IsStudentOrTeacher,
    ]

    def get_exception_handler(self):
        return v1_exception_handler

    def dispatch(self, request, *args, **kwargs):
        try:
            return super().dispatch(request, *args, **kwargs)
        except Exception as exc:
            return v1_exception_handler(exc, {"view": self, "request": request})


class PaymentIntentCreateView(_BasePaymentConsumerAPIView):
    """POST /api/v1/payments/intents: idempotent stock/slot hold & gateway session."""

    def post(self, request):
        idempotency_key = validate_idempotency_key(request.headers.get("Idempotency-Key"))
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
                provider=validated["provider"],
                customer_phone=validated["customer_phone"],
                is_takeaway=bool(validated.get("is_takeaway", False)),
                items=[
                    PaymentIntentItemInput(
                        menu_item_id=item["menu_item_id"],
                        quantity=item["quantity"],
                    )
                    for item in validated["items"]
                ],
            )
        )
        http_status = (
            status.HTTP_200_OK if result.get("is_replay") else status.HTTP_201_CREATED
        )
        return Response(
            {
                "intent_id": result["intent_id"],
                "upi_uri": result["upi_uri"],
                "payment_url": result["payment_url"],
                "expires_at": result["expires_at"],
                "amount_paise": result["amount_paise"],
            },
            status=http_status,
        )


class PaymentIntentStatusView(_BasePaymentConsumerAPIView):
    """GET /api/v1/payments/intents/<uuid:intent_id>/status: expire or reconcile."""

    def get(self, request, intent_id: str):
        parsed_intent_id = _parse_intent_uuid(intent_id)
        use_case = build_payment_use_cases()["get_payment_intent_status"]
        result = use_case.execute(
            tenant_id=request.tenant.id,
            actor_user_id=request.user.id,
            intent_id=parsed_intent_id,
        )
        return Response(
            {
                "status": result["status"],
                "order_id": result["order_id"],
            },
            status=status.HTTP_200_OK,
        )


@method_decorator(csrf_exempt, name="dispatch")
class ZohoWebhookView(APIView):
    """POST /api/v1/payments/webhooks/zoho: HMAC-authenticated webhook receiver."""

    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = []

    def get_exception_handler(self):
        return v1_exception_handler

    def dispatch(self, request, *args, **kwargs):
        try:
            return super().dispatch(request, *args, **kwargs)
        except Exception as exc:
            return v1_exception_handler(exc, {"view": self, "request": request})

    def post(self, request):
        signature_header = (
            request.headers.get("X-Zoho-Webhook-Signature")
            or request.headers.get("X-Zoho-Signature")
            or ""
        )
        use_case = build_payment_use_cases()["verify_zoho_webhook"]
        result = use_case.execute(
            VerifyZohoWebhookCommand(
                raw_body=request.body,
                signature_header=signature_header,
            )
        )
        return Response(result, status=status.HTTP_200_OK)
