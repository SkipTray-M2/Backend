"""Thin DRF APIViews for idempotent payment intent creation and status reconciliation."""

from __future__ import annotations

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
    ConfirmPaymentRefundUseCase,
    CreatePaymentIntentCommand,
    CreatePaymentIntentUseCase,
    GetPaymentIntentStatusUseCase,
    PaymentIntentItemInput,
    ProcessPaymentWebhookUseCase,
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
from infrastructure.payments.gateways import ZohoPaymentsAdapter
from infrastructure.payments.repositories import DjangoPaymentIntentRepository
from infrastructure.persistence.uow import DjangoUnitOfWork
from interface.v1.exceptions import v1_exception_handler
from interface.v1.payments.serializers import CreatePaymentIntentSerializer
from interface.v1.payments.throttles import (
    PaymentIntentIPThrottle,
    PaymentIntentUserThrottle,
    ZohoWebhookIPThrottle,
)


def build_payment_use_cases(
    *,
    gateway: PaymentGatewayPort | dict[str, PaymentGatewayPort] | None = None,
    uow_factory=DjangoUnitOfWork,
) -> dict[str, Any]:
    """Wire payment intent repository, gateway adapters, and use cases."""
    intent_repo = DjangoPaymentIntentRepository()
    resolved_gateway: PaymentGatewayPort | dict[str, PaymentGatewayPort] = (
        gateway
        if gateway is not None
        else {
            "ZOHO_PAY": ZohoPaymentsAdapter(),
        }
    )
    return {
        "create_payment_intent": CreatePaymentIntentUseCase(
            uow_factory,
            intent_repo,
            resolved_gateway,
        ),
        "get_payment_intent_status": GetPaymentIntentStatusUseCase(
            uow_factory,
            intent_repo,
            resolved_gateway,
        ),
        "verify_zoho_webhook": VerifyZohoWebhookUseCase(intent_repo),
        "process_payment_webhook": ProcessPaymentWebhookUseCase(
            uow_factory,
            intent_repo,
        ),
        "confirm_payment_refund": ConfirmPaymentRefundUseCase(
            uow_factory,
            intent_repo,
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

    throttle_classes = (PaymentIntentUserThrottle, PaymentIntentIPThrottle)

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
                "provider": result["provider"],
                "currency": result["currency"],
                "subtotal_paise": result["subtotal_paise"],
                "gst_rate_percent": result["gst_rate_percent"],
                "gst_amount_paise": result["gst_amount_paise"],
                "is_tax_inclusive": result["is_tax_inclusive"],
                "amount_paise": result["amount_paise"],
                "status": result["status"],
                "upi_uri": result["upi_uri"],
                "payment_url": result["payment_url"],
                "expires_at": result["expires_at"],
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
    """POST /api/v1/payments/webhooks/zoho: authenticated Zoho Payments webhook."""

    authentication_classes: tuple = ()
    permission_classes = (AllowAny,)
    throttle_classes = (ZohoWebhookIPThrottle,)

    def get_exception_handler(self):
        return v1_exception_handler

    def dispatch(self, request, *args, **kwargs):
        try:
            return super().dispatch(request, *args, **kwargs)
        except Exception as exc:
            return v1_exception_handler(exc, {"view": self, "request": request})

    def post(self, request):
        raw_body = bytes(request.body)
        signature_header = request.headers.get("X-Zoho-Webhook-Signature") or ""
        webhook_secret = getattr(settings, "ZOHO_PAY_WEBHOOK_SECRET", None) or ""
        use_cases = build_payment_use_cases()
        with DjangoUnitOfWork():
            verified = use_cases["verify_zoho_webhook"].execute(
                raw_body=raw_body,
                signature_header=signature_header,
                webhook_secret=webhook_secret,
            )
            if verified["duplicate"]:
                return Response(
                    {
                        "status": "duplicate",
                        "duplicate": True,
                        "event_id": verified["event_id"],
                    },
                    status=status.HTTP_200_OK,
                )
            result = use_cases["process_payment_webhook"].reconcile_verified_event(
                payload=verified["payload"],
                provider_event_id=verified["event_id"],
                event_type=verified["event_type"],
                provider_order_id=verified["provider_order_id"],
            )
        return Response(result, status=status.HTTP_200_OK)
