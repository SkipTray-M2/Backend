"""DRF APIViews for Cryptographic Counter Handover (/api/v1/orders/*)."""

from __future__ import annotations

import json
from uuid import UUID

from django.conf import settings
from django.db import connection
from rest_framework import serializers, status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from application.orders.override_collection import ManualCollectionOverrideCommand
from application.orders.reset_otp import ResetOTPAttemptsCommand
from application.orders.verify_pickup import HandoverActor, VerifyPickupCommand
from domain.common.exceptions import ForbiddenDomainException, ValidationDomainException
from infrastructure.auth.authentication import SupabaseJWTAuthentication
from infrastructure.auth.permissions import (
    IsCanteenAdmin,
    IsCanteenStaffOrAdmin,
    ResolveTenantPermission,
)
from infrastructure.persistence.repositories import fetch_orders_payment_details
from interface.v1.container import build_dev4_use_cases
from interface.v1.exceptions import v1_exception_handler


class VerifyPickupRequestSerializer(serializers.Serializer):
    order_id = serializers.UUIDField(required=False, allow_null=True, default=None)
    otp_code = serializers.CharField(required=False, allow_blank=True, default="")
    qr_token = serializers.CharField(required=False, allow_blank=True, default="")
    preview_only = serializers.BooleanField(required=False, default=False)

    def validate(self, attrs: dict) -> dict:
        order_id = attrs.get("order_id")
        otp_code = (attrs.get("otp_code") or "").strip()
        qr_token = (attrs.get("qr_token") or "").strip()

        if qr_token and (not order_id or not otp_code):
            parsed_order_id = None
            parsed_otp = ""
            if qr_token.startswith("{"):
                try:
                    payload = json.loads(qr_token)
                except ValueError as exc:
                    raise serializers.ValidationError({"qr_token": "Invalid QR payload."}) from exc
                if not isinstance(payload, dict):
                    raise serializers.ValidationError({"qr_token": "Invalid QR payload."})
                parsed_order_id = payload.get("order_id") or payload.get("orderId")
                raw_otp = payload.get("otp_code") or payload.get("otp") or payload.get("otpCode")
                parsed_otp = str(raw_otp).strip() if raw_otp is not None else ""
            elif ":" in qr_token:
                left, right = qr_token.split(":", 1)
                parsed_order_id = left.strip()
                parsed_otp = right.strip()
            else:
                parsed_order_id = qr_token

            if not order_id and parsed_order_id:
                try:
                    order_id = UUID(str(parsed_order_id).strip())
                except (TypeError, ValueError) as exc:
                    raise serializers.ValidationError({"qr_token": "Invalid QR order reference."}) from exc
            if not otp_code and parsed_otp:
                otp_code = parsed_otp

        if len(otp_code) != 6 or not otp_code.isdigit():
            raise serializers.ValidationError({"otp_code": "Ensure this field has 6 digits."})

        attrs["order_id"] = order_id
        attrs["otp_code"] = otp_code
        attrs["preview_only"] = bool(attrs.get("preview_only", False))
        return attrs


def _get_order_handover_details(
    order_id: UUID,
) -> tuple[int, bool, str | None, str | None, list[dict[str, object]]]:
    """Safely fetch order_number, is_takeaway, pickup_time, customer_name, and line items."""
    order_number = 0
    is_takeaway = False
    pickup_time: str | None = None
    customer_name: str | None = None
    user_id_raw = None
    items: list[dict[str, object]] = []
    existing_tables = set(connection.introspection.table_names())
    oid = order_id.hex if connection.vendor == "sqlite" else str(order_id)

    if "orders" in existing_tables:
        with connection.cursor() as cursor:
            cols = {
                col.name
                for col in connection.introspection.get_table_description(cursor, "orders")
            }
            select_cols = [
                c
                for c in ("order_number", "is_takeaway", "pickup_time", "user_id")
                if c in cols
            ]
            if select_cols:
                cursor.execute(
                    f"SELECT {', '.join(select_cols)} FROM orders WHERE id = %s",
                    [oid],
                )
                row = cursor.fetchone()
                if row:
                    mapping = dict(zip(select_cols, row))
                    order_number = int(mapping.get("order_number") or 0)
                    is_takeaway = bool(mapping.get("is_takeaway") or False)
                    raw_pickup = mapping.get("pickup_time")
                    pickup_time = str(raw_pickup) if raw_pickup else None
                    user_id_raw = mapping.get("user_id")

    if user_id_raw and "profiles" in existing_tables:
        with connection.cursor() as cursor:
            cursor.execute("SELECT name FROM profiles WHERE id = %s", [user_id_raw])
            prow = cursor.fetchone()
            if prow and prow[0]:
                customer_name = str(prow[0])

    if "order_items" in existing_tables and "menu_items" in existing_tables:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT oi.id, oi.menu_item_id, mi.name, oi.quantity
                FROM order_items oi
                LEFT JOIN menu_items mi ON mi.id = oi.menu_item_id
                WHERE oi.order_id = %s
                """,
                [oid],
            )
            for row_id, menu_item_id, item_name, qty in cursor.fetchall():
                resolved_name = item_name or "Menu Item"
                items.append(
                    {
                        "id": str(row_id),
                        "menu_item_id": str(menu_item_id),
                        "item_name": resolved_name,
                        "name": resolved_name,
                        "quantity": int(qty or 1),
                    }
                )

    return order_number, is_takeaway, pickup_time, customer_name, items


class OverrideCollectionRequestSerializer(serializers.Serializer):
    reason = serializers.CharField(required=True, allow_blank=True)


def _client_ip(request: Request) -> str | None:
    num_proxies = settings.REST_FRAMEWORK.get("NUM_PROXIES", 0)
    if num_proxies > 0:
        forwarded = request.META.get("HTTP_X_FORWARDED_FOR")
        if forwarded:
            parts = [p.strip() for p in forwarded.split(",") if p.strip()]
            if parts:
                return parts[-min(num_proxies, len(parts))]
    return request.META.get("REMOTE_ADDR")


def _parse_uuid(raw: UUID | str, field_name: str) -> UUID:
    if isinstance(raw, UUID):
        return raw
    try:
        return UUID(str(raw).strip())
    except (TypeError, ValueError) as exc:
        raise ValidationDomainException(
            f"Invalid UUID for '{field_name}'.", code="INVALID_UUID"
        ) from exc


def _extract_actor(request: Request) -> HandoverActor:
    user = request.user
    tenant = getattr(request, "tenant", None)
    raw_tenant_id = getattr(tenant, "id", None) or getattr(user, "tenant_id", None)
    raw_user_id = getattr(user, "id", None)
    if raw_user_id is None or raw_tenant_id is None:
        raise ForbiddenDomainException("Missing tenant or user context.")
    raw_canteen_id = getattr(user, "canteen_id", None)
    return HandoverActor(
        user_id=_parse_uuid(raw_user_id, "user_id"),
        tenant_id=_parse_uuid(raw_tenant_id, "tenant_id"),
        canteen_id=_parse_uuid(raw_canteen_id, "canteen_id")
        if raw_canteen_id is not None
        else None,
        role=str(getattr(user, "role", "")),
        ip_address=_client_ip(request),
    )


class BaseHandoverAPIView(APIView):
    """Base view enforcing SupabaseJWTAuthentication and { error, code } handling."""

    authentication_classes = (SupabaseJWTAuthentication,)
    permission_classes = (ResolveTenantPermission, IsCanteenStaffOrAdmin)

    def get_exception_handler(self):
        return v1_exception_handler

    def dispatch(self, request, *args, **kwargs):
        try:
            return super().dispatch(request, *args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            return v1_exception_handler(exc, {"view": self, "request": request})


class VerifyPickupView(BaseHandoverAPIView):
    """POST /api/v1/orders/verify-pickup"""

    throttle_scope = "pickup_verify"

    def post(self, request: Request) -> Response:
        serializer = VerifyPickupRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        cmd = VerifyPickupCommand(
            order_id=data["order_id"],
            otp_code=data["otp_code"],
            actor=_extract_actor(request),
            preview_only=bool(data.get("preview_only", False)),
        )
        result = build_dev4_use_cases()["verify_pickup"].execute(cmd)
        order_number, is_takeaway, pickup_time, customer_name, items = (
            _get_order_handover_details(result.order_id)
        )
        payment_status, transaction_reference_number = fetch_orders_payment_details(
            [result.order_id]
        ).get(result.order_id, (None, None))

        return Response(
            {
                "order_id": str(result.order_id),
                "order_number": order_number,
                "is_takeaway": is_takeaway,
                "pickup_time": pickup_time,
                "customer_name": customer_name,
                "items": items,
                "payment_status": payment_status,
                "transaction_reference_number": transaction_reference_number,
                "status": result.status,
                "collected_at": result.collected_at.isoformat()
                if result.collected_at
                else None,
                "otp_used_at": result.otp_used_at.isoformat()
                if result.otp_used_at
                else None,
            },
            status=status.HTTP_200_OK,
        )


class ResetOTPView(BaseHandoverAPIView):
    """POST /api/v1/orders/{id}/reset-otp (IsCanteenAdmin)"""

    permission_classes = (ResolveTenantPermission, IsCanteenAdmin)

    def post(self, request: Request, order_id: str) -> Response:
        cmd = ResetOTPAttemptsCommand(
            order_id=_parse_uuid(order_id, "order_id"),
            actor=_extract_actor(request),
        )
        result = build_dev4_use_cases()["reset_otp"].execute(cmd)

        return Response(
            {
                "order_id": str(result.order_id),
                "challenge_id": str(result.challenge_id),
                "status": result.status,
                "attempts": result.attempts,
            },
            status=status.HTTP_200_OK,
        )


class OverrideCollectionView(BaseHandoverAPIView):
    """POST /api/v1/orders/{id}/override-collection"""

    def post(self, request: Request, order_id: str) -> Response:
        serializer = OverrideCollectionRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        cmd = ManualCollectionOverrideCommand(
            order_id=_parse_uuid(order_id, "order_id"),
            reason=serializer.validated_data["reason"],
            actor=_extract_actor(request),
        )
        result = build_dev4_use_cases()["override_collection"].execute(cmd)
        order_number, is_takeaway, pickup_time, customer_name, items = (
            _get_order_handover_details(result.order_id)
        )
        payment_status, transaction_reference_number = fetch_orders_payment_details(
            [result.order_id]
        ).get(result.order_id, (None, None))

        return Response(
            {
                "order_id": str(result.order_id),
                "order_number": order_number,
                "is_takeaway": is_takeaway,
                "pickup_time": pickup_time,
                "customer_name": customer_name,
                "items": items,
                "payment_status": payment_status,
                "transaction_reference_number": transaction_reference_number,
                "status": result.status,
                "collected_at": result.collected_at.isoformat(),
                "reason": result.reason,
            },
            status=status.HTTP_200_OK,
        )
