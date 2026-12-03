"""DRF APIViews for PRD 3B Canteen Menu, Inventory, Schedule, and Tax Configuration."""

from __future__ import annotations

from uuid import UUID

from rest_framework import serializers, status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from application.canteens.admin_config import UpdateCanteenTaxConfigCommand
from application.canteens.admin_inventory import (
    CreateInventoryProductCommand,
    RecordDailyFoodCommand,
    RecordStockMovementCommand,
)
from application.canteens.admin_menu import AdminActor, UpsertMenuItemCommand
from domain.canteens.scheduling import LunchSlotConfigData
from domain.common.exceptions import ForbiddenDomainException, ValidationDomainException
from infrastructure.auth.authentication import SupabaseJWTAuthentication
from infrastructure.auth.permissions import IsCanteenAdmin
from interface.v1.container import build_prd3b_canteen_use_cases
from interface.v1.exceptions import v1_exception_handler
from interface.v1.orders.handover_views import _client_ip


def _parse_uuid(raw: UUID | str, field_name: str) -> UUID:
    if isinstance(raw, UUID):
        return raw
    try:
        return UUID(str(raw).strip())
    except (TypeError, ValueError) as exc:
        raise ValidationDomainException(
            f"Invalid UUID for '{field_name}'.", code="INVALID_UUID"
        ) from exc


def extract_admin_actor(request: Request) -> AdminActor:
    user = request.user
    tenant = getattr(request, "tenant", None)
    raw_tenant_id = getattr(tenant, "id", None) or getattr(user, "tenant_id", None)
    raw_user_id = getattr(user, "id", None)
    if raw_user_id is None or raw_tenant_id is None:
        raise ForbiddenDomainException("Missing tenant or user context.")
    raw_canteen_id = getattr(user, "canteen_id", None)
    return AdminActor(
        user_id=_parse_uuid(raw_user_id, "user_id"),
        tenant_id=_parse_uuid(raw_tenant_id, "tenant_id"),
        canteen_id=(
            _parse_uuid(raw_canteen_id, "canteen_id")
            if raw_canteen_id is not None
            else None
        ),
        role=str(getattr(user, "role", "")),
        ip_address=_client_ip(request),
    )


def _serialize_menu_item(item) -> dict:
    return {
        "id": str(item.id),
        "canteen_id": str(item.canteen_id),
        "name": item.name,
        "veg_non_veg": item.veg_non_veg,
        "is_sold_out": item.is_sold_out,
        "price": f"{item.price:.2f}",
        "prep_time_minutes": item.prep_time_minutes,
        "category": item.category,
        "gst_rate_percent": (
            f"{item.gst_rate_percent:.2f}"
            if item.gst_rate_percent is not None
            else None
        ),
        "hsn_code": item.hsn_code,
        "is_special": item.is_special,
        "special_tag": item.special_tag,
        "special_expires_at": (
            item.special_expires_at.isoformat() if item.special_expires_at else None
        ),
        "inv_product_id": str(item.inv_product_id) if item.inv_product_id else None,
        "created_at": item.created_at.isoformat() if item.created_at else None,
        "updated_at": item.updated_at.isoformat() if item.updated_at else None,
    }


def _serialize_inv_product(prod) -> dict:
    return {
        "id": str(prod.id),
        "canteen_id": str(prod.canteen_id),
        "product_name": prod.product_name,
        "category": prod.category,
        "product_type": prod.product_type,
        "sku": prod.sku,
        "purchase_price": (
            f"{prod.purchase_price:.2f}" if prod.purchase_price is not None else None
        ),
        "selling_price": f"{prod.selling_price:.2f}",
        "current_stock": f"{prod.current_stock:.2f}",
        "min_stock": f"{prod.min_stock:.2f}",
        "expiry_date": prod.expiry_date.isoformat() if prod.expiry_date else None,
    }


class MenuItemSerializer(serializers.Serializer):
    name = serializers.CharField(required=True)
    price = serializers.DecimalField(max_digits=10, decimal_places=2, required=True)
    veg_non_veg = serializers.CharField(required=True)
    category = serializers.CharField(required=False, default="Meals")
    prep_time_minutes = serializers.IntegerField(required=False, default=10)
    gst_rate_percent = serializers.DecimalField(
        max_digits=5, decimal_places=2, required=False, allow_null=True
    )
    hsn_code = serializers.CharField(required=False, default="996331")
    inv_product_id = serializers.UUIDField(required=False, allow_null=True)
    is_sold_out = serializers.BooleanField(required=False, default=False)


class PartialMenuItemSerializer(serializers.Serializer):
    name = serializers.CharField(required=False)
    price = serializers.DecimalField(max_digits=10, decimal_places=2, required=False)
    veg_non_veg = serializers.CharField(required=False)
    category = serializers.CharField(required=False)
    prep_time_minutes = serializers.IntegerField(required=False)
    gst_rate_percent = serializers.DecimalField(
        max_digits=5, decimal_places=2, required=False, allow_null=True
    )
    hsn_code = serializers.CharField(required=False)
    inv_product_id = serializers.UUIDField(required=False, allow_null=True)
    is_sold_out = serializers.BooleanField(required=False)


class InvProductSerializer(serializers.Serializer):
    product_name = serializers.CharField(required=True)
    product_type = serializers.CharField(required=True)
    selling_price = serializers.DecimalField(
        max_digits=10, decimal_places=2, required=True
    )
    category = serializers.CharField(required=False, allow_null=True, default=None)
    sku = serializers.CharField(required=False, allow_null=True, default=None)
    purchase_price = serializers.DecimalField(
        max_digits=10, decimal_places=2, required=False, allow_null=True, default=None
    )
    current_stock = serializers.DecimalField(
        max_digits=10, decimal_places=2, required=False, default=0
    )
    min_stock = serializers.DecimalField(
        max_digits=10, decimal_places=2, required=False, default=0
    )
    expiry_date = serializers.DateField(required=False, allow_null=True, default=None)


class StockMovementSerializer(serializers.Serializer):
    product_id = serializers.UUIDField(required=True)
    transaction_type = serializers.CharField(required=True)
    quantity = serializers.DecimalField(max_digits=10, decimal_places=2, required=True)
    notes = serializers.CharField(
        required=False, allow_null=True, allow_blank=True, default=None
    )


class DailyFoodSerializer(serializers.Serializer):
    product_id = serializers.UUIDField(required=True)
    record_date = serializers.DateField(required=True)
    opening_quantity = serializers.DecimalField(
        max_digits=10, decimal_places=2, required=True
    )
    sold_quantity = serializers.DecimalField(
        max_digits=10, decimal_places=2, required=False, default=0
    )
    wasted_quantity = serializers.DecimalField(
        max_digits=10, decimal_places=2, required=False, default=0
    )


class LunchSlotConfigSerializer(serializers.Serializer):
    service_start_time = serializers.CharField(required=True)
    service_end_time = serializers.CharField(required=True)
    slot_duration_minutes = serializers.IntegerField(required=False, default=15)
    min_notice_minutes = serializers.IntegerField(required=False, default=30)
    is_lunch_enabled = serializers.BooleanField(required=False, default=True)
    is_sunday_closed = serializers.BooleanField(required=False, default=True)
    disabled_slots = serializers.ListField(
        child=serializers.CharField(), required=False, default=list
    )
    slot_capacities = serializers.DictField(
        child=serializers.IntegerField(), required=False, default=dict
    )
    custom_slots = serializers.ListField(required=False, default=list)
    default_prep_time_minutes = serializers.IntegerField(required=False, default=10)
    max_concurrent_orders = serializers.IntegerField(required=False, default=15)
    order_cutoff_minutes = serializers.IntegerField(required=False, default=15)
    slot_mode = serializers.CharField(required=False, default="FIXED")


class TaxConfigSerializer(serializers.Serializer):
    gst_rate_percent = serializers.DecimalField(
        max_digits=5, decimal_places=2, required=True
    )
    is_tax_inclusive = serializers.BooleanField(required=False, default=True)
    gstin = serializers.CharField(
        required=False, allow_null=True, allow_blank=True, default=None
    )


class BaseCanteenAdminAPIView(APIView):
    authentication_classes = (SupabaseJWTAuthentication,)
    permission_classes = (IsCanteenAdmin,)

    def get_exception_handler(self):
        return v1_exception_handler

    def dispatch(self, request, *args, **kwargs):
        try:
            return super().dispatch(request, *args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            return v1_exception_handler(exc, {"view": self, "request": request})


class CanteenMenuItemsView(BaseCanteenAdminAPIView):
    """GET / POST /api/v1/canteens/{canteen_id}/items"""

    def get(self, request: Request, canteen_id: str) -> Response:
        items = build_prd3b_canteen_use_cases()["list_menu"].execute(
            actor=extract_admin_actor(request),
            canteen_id=_parse_uuid(canteen_id, "canteen_id"),
        )
        return Response(
            {"results": [_serialize_menu_item(it) for it in items]},
            status=status.HTTP_200_OK,
        )

    def post(self, request: Request, canteen_id: str) -> Response:
        serializer = MenuItemSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        created = build_prd3b_canteen_use_cases()["upsert_menu"].execute(
            UpsertMenuItemCommand(
                actor=extract_admin_actor(request),
                canteen_id=_parse_uuid(canteen_id, "canteen_id"),
                name=data["name"],
                price=data["price"],
                veg_non_veg=data["veg_non_veg"],
                category=data["category"],
                prep_time_minutes=data["prep_time_minutes"],
                gst_rate_percent=data.get("gst_rate_percent"),
                hsn_code=data["hsn_code"],
                inv_product_id=data.get("inv_product_id"),
                is_sold_out=data.get("is_sold_out", False),
                inv_product_id_provided="inv_product_id" in request.data,
                gst_rate_provided="gst_rate_percent" in request.data,
            )
        )
        return Response(_serialize_menu_item(created), status=status.HTTP_201_CREATED)


class CanteenMenuItemDetailView(BaseCanteenAdminAPIView):
    """PATCH / DELETE /api/v1/canteens/{canteen_id}/items/{item_id}"""

    def patch(self, request: Request, canteen_id: str, item_id: str) -> Response:
        serializer = PartialMenuItemSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        updated = build_prd3b_canteen_use_cases()["upsert_menu"].execute(
            UpsertMenuItemCommand(
                actor=extract_admin_actor(request),
                canteen_id=_parse_uuid(canteen_id, "canteen_id"),
                item_id=_parse_uuid(item_id, "item_id"),
                name=data.get("name"),
                price=data.get("price"),
                veg_non_veg=data.get("veg_non_veg"),
                category=data.get("category"),
                prep_time_minutes=data.get("prep_time_minutes"),
                gst_rate_percent=data.get("gst_rate_percent"),
                hsn_code=data.get("hsn_code"),
                inv_product_id=data.get("inv_product_id"),
                is_sold_out=data.get("is_sold_out"),
                inv_product_id_provided="inv_product_id" in request.data,
                gst_rate_provided="gst_rate_percent" in request.data,
            )
        )
        return Response(_serialize_menu_item(updated), status=status.HTTP_200_OK)

    def delete(self, request: Request, canteen_id: str, item_id: str) -> Response:
        build_prd3b_canteen_use_cases()["delete_menu"].execute(
            actor=extract_admin_actor(request),
            canteen_id=_parse_uuid(canteen_id, "canteen_id"),
            item_id=_parse_uuid(item_id, "item_id"),
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class InventoryProductsView(BaseCanteenAdminAPIView):
    """GET / POST /api/v1/canteens/{canteen_id}/inventory/products"""

    def get(self, request: Request, canteen_id: str) -> Response:
        products = build_prd3b_canteen_use_cases()["list_products"].execute(
            actor=extract_admin_actor(request),
            canteen_id=_parse_uuid(canteen_id, "canteen_id"),
        )
        return Response(
            {"results": [_serialize_inv_product(p) for p in products]},
            status=status.HTTP_200_OK,
        )

    def post(self, request: Request, canteen_id: str) -> Response:
        serializer = InvProductSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        created = build_prd3b_canteen_use_cases()["create_product"].execute(
            CreateInventoryProductCommand(
                actor=extract_admin_actor(request),
                canteen_id=_parse_uuid(canteen_id, "canteen_id"),
                product_name=data["product_name"],
                product_type=data["product_type"],
                selling_price=data["selling_price"],
                category=data.get("category"),
                sku=data.get("sku"),
                purchase_price=data.get("purchase_price"),
                current_stock=data.get("current_stock", 0),
                min_stock=data.get("min_stock", 0),
                expiry_date=data.get("expiry_date"),
            )
        )
        return Response(_serialize_inv_product(created), status=status.HTTP_201_CREATED)


class InventoryLedgerView(BaseCanteenAdminAPIView):
    """GET /api/v1/canteens/{canteen_id}/inventory/ledger?product_id=&page=&limit="""

    def get(self, request: Request, canteen_id: str) -> Response:
        raw_pid = request.query_params.get("product_id")
        product_id = _parse_uuid(raw_pid, "product_id") if raw_pid else None
        try:
            page = int(request.query_params.get("page") or 1)
            limit = int(request.query_params.get("limit") or 25)
        except ValueError as exc:
            raise ValidationDomainException(
                "Invalid pagination parameter.", code="INVALID_PAGINATION"
            ) from exc

        res = build_prd3b_canteen_use_cases()["list_ledger"].execute(
            actor=extract_admin_actor(request),
            canteen_id=_parse_uuid(canteen_id, "canteen_id"),
            product_id=product_id,
            page=page,
            limit=limit,
        )
        return Response(res, status=status.HTTP_200_OK)


class InventoryMovementsView(BaseCanteenAdminAPIView):
    """POST /api/v1/canteens/{canteen_id}/inventory/movements"""

    def post(self, request: Request, canteen_id: str) -> Response:
        serializer = StockMovementSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        res = build_prd3b_canteen_use_cases()["record_movement"].execute(
            RecordStockMovementCommand(
                actor=extract_admin_actor(request),
                canteen_id=_parse_uuid(canteen_id, "canteen_id"),
                product_id=data["product_id"],
                transaction_type=data["transaction_type"],
                quantity=data["quantity"],
                notes=data.get("notes"),
            )
        )
        return Response(res, status=status.HTTP_201_CREATED)


class DailyFoodView(BaseCanteenAdminAPIView):
    """POST /api/v1/canteens/{canteen_id}/inventory/daily-food"""

    def post(self, request: Request, canteen_id: str) -> Response:
        serializer = DailyFoodSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        rec = build_prd3b_canteen_use_cases()["record_daily_food"].execute(
            RecordDailyFoodCommand(
                actor=extract_admin_actor(request),
                canteen_id=_parse_uuid(canteen_id, "canteen_id"),
                product_id=data["product_id"],
                record_date=data["record_date"],
                opening_quantity=data["opening_quantity"],
                sold_quantity=data.get("sold_quantity", 0),
                wasted_quantity=data.get("wasted_quantity", 0),
            )
        )
        return Response(
            {
                "id": str(rec.id),
                "product_id": str(rec.product_id),
                "record_date": rec.record_date.isoformat(),
                "opening_quantity": f"{rec.opening_quantity:.2f}",
                "sold_quantity": f"{rec.sold_quantity:.2f}",
                "wasted_quantity": f"{rec.wasted_quantity:.2f}",
                "updated_at": rec.updated_at.isoformat() if rec.updated_at else None,
            },
            status=status.HTTP_200_OK,
        )


def _serialize_schedule(cfg: LunchSlotConfigData) -> dict:
    return {
        "service_start_time": cfg.service_start_time,
        "service_end_time": cfg.service_end_time,
        "slot_duration_minutes": cfg.slot_duration_minutes,
        "min_notice_minutes": cfg.min_notice_minutes,
        "is_lunch_enabled": cfg.is_lunch_enabled,
        "is_sunday_closed": cfg.is_sunday_closed,
        "disabled_slots": list(cfg.disabled_slots),
        "slot_capacities": dict(cfg.slot_capacities or {}),
        "custom_slots": list(cfg.custom_slots),
        "default_prep_time_minutes": cfg.default_prep_time_minutes,
        "max_concurrent_orders": cfg.max_concurrent_orders,
        "order_cutoff_minutes": cfg.order_cutoff_minutes,
        "slot_mode": cfg.slot_mode,
    }


class CanteenScheduleView(BaseCanteenAdminAPIView):
    """GET / PUT /api/v1/canteens/{canteen_id}/schedule"""

    def get(self, request: Request, canteen_id: str) -> Response:
        cfg = build_prd3b_canteen_use_cases()["get_schedule"].execute(
            actor=extract_admin_actor(request),
            canteen_id=_parse_uuid(canteen_id, "canteen_id"),
        )
        return Response(_serialize_schedule(cfg), status=status.HTTP_200_OK)

    def put(self, request: Request, canteen_id: str) -> Response:
        serializer = LunchSlotConfigSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        d = serializer.validated_data

        cfg = LunchSlotConfigData(
            service_start_time=d["service_start_time"],
            service_end_time=d["service_end_time"],
            slot_duration_minutes=d["slot_duration_minutes"],
            min_notice_minutes=d["min_notice_minutes"],
            is_lunch_enabled=d["is_lunch_enabled"],
            is_sunday_closed=d["is_sunday_closed"],
            disabled_slots=tuple(d.get("disabled_slots") or ()),
            slot_capacities=dict(d.get("slot_capacities") or {}),
            custom_slots=tuple(d.get("custom_slots") or ()),
            default_prep_time_minutes=d["default_prep_time_minutes"],
            max_concurrent_orders=d["max_concurrent_orders"],
            order_cutoff_minutes=d["order_cutoff_minutes"],
            slot_mode=d["slot_mode"],
        )
        updated = build_prd3b_canteen_use_cases()["update_schedule"].execute(
            actor=extract_admin_actor(request),
            canteen_id=_parse_uuid(canteen_id, "canteen_id"),
            config=cfg,
        )
        return Response(_serialize_schedule(updated), status=status.HTTP_200_OK)


class CanteenTaxConfigView(BaseCanteenAdminAPIView):
    """GET / PUT /api/v1/canteens/{canteen_id}/tax-config"""

    def get(self, request: Request, canteen_id: str) -> Response:
        cfg = build_prd3b_canteen_use_cases()["get_tax_config"].execute(
            actor=extract_admin_actor(request),
            canteen_id=_parse_uuid(canteen_id, "canteen_id"),
        )
        return Response(
            {
                "gst_rate_percent": f"{cfg.gst_rate_percent:.2f}",
                "is_tax_inclusive": cfg.is_tax_inclusive,
                "gstin": cfg.gstin,
            },
            status=status.HTTP_200_OK,
        )

    def put(self, request: Request, canteen_id: str) -> Response:
        serializer = TaxConfigSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        d = serializer.validated_data

        updated = build_prd3b_canteen_use_cases()["update_tax_config"].execute(
            UpdateCanteenTaxConfigCommand(
                actor=extract_admin_actor(request),
                canteen_id=_parse_uuid(canteen_id, "canteen_id"),
                gst_rate_percent=d["gst_rate_percent"],
                is_tax_inclusive=d["is_tax_inclusive"],
                gstin=d.get("gstin"),
            )
        )
        return Response(
            {
                "gst_rate_percent": f"{updated.gst_rate_percent:.2f}",
                "is_tax_inclusive": updated.is_tax_inclusive,
                "gstin": updated.gstin,
            },
            status=status.HTTP_200_OK,
        )
