"""Canteen Admin Schedule and Tax Config views (/api/v1/canteens/{id}/schedule|tax-config)."""

from __future__ import annotations

from uuid import UUID

from rest_framework import serializers, status
from rest_framework.response import Response

from application.canteens.update_schedule import get_canteen_schedule, update_canteen_schedule
from application.canteens.update_tax_config import get_canteen_tax_config, update_canteen_tax_config
from infrastructure.persistence.canteen_admin_repositories import DjangoCanteenConfigRepository
from infrastructure.persistence.uow import DjangoUnitOfWork
from interface.v1.canteen_admin import CanteenAdminAPIView


class ScheduleUpdateSerializer(serializers.Serializer):
    slot_mode = serializers.CharField(max_length=16)
    slots = serializers.ListField(child=serializers.DictField())


class TaxConfigUpdateSerializer(serializers.Serializer):
    gst_rate_percent = serializers.DecimalField(max_digits=5, decimal_places=2)
    gstin = serializers.CharField(max_length=20, required=False, allow_blank=True, default="")
    is_tax_inclusive = serializers.BooleanField(required=False, default=True)


class CanteenScheduleView(CanteenAdminAPIView):
    def get(self, request, canteen_id: str):
        data = get_canteen_schedule(
            actor=request.user,
            canteen_id=UUID(canteen_id),
            config_repo=DjangoCanteenConfigRepository(),
        )
        data["canteen_id"] = str(data["canteen_id"])
        return Response(data, status=status.HTTP_200_OK)

    def put(self, request, canteen_id: str):
        serializer = ScheduleUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        cfg = update_canteen_schedule(
            actor=request.user,
            canteen_id=UUID(canteen_id),
            config_repo=DjangoCanteenConfigRepository(),
            uow=DjangoUnitOfWork(),
            **serializer.validated_data,
        )
        return Response(
            {
                "canteen_id": str(cfg.canteen_id),
                "slot_mode": cfg.slot_mode,
                "timezone": cfg.timezone,
                "slots": cfg.slots,
            },
            status=status.HTTP_200_OK,
        )


class CanteenTaxConfigView(CanteenAdminAPIView):
    def get(self, request, canteen_id: str):
        data = get_canteen_tax_config(
            actor=request.user,
            canteen_id=UUID(canteen_id),
            config_repo=DjangoCanteenConfigRepository(),
        )
        return Response(
            {
                "canteen_id": str(data["canteen_id"]),
                "gst_rate_percent": str(data["gst_rate_percent"]),
                "gstin": data["gstin"],
                "is_tax_inclusive": data["is_tax_inclusive"],
            },
            status=status.HTTP_200_OK,
        )

    def put(self, request, canteen_id: str):
        serializer = TaxConfigUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        cfg = update_canteen_tax_config(
            actor=request.user,
            canteen_id=UUID(canteen_id),
            config_repo=DjangoCanteenConfigRepository(),
            uow=DjangoUnitOfWork(),
            **serializer.validated_data,
        )
        return Response(
            {
                "canteen_id": str(cfg.canteen_id),
                "gst_rate_percent": str(cfg.gst_rate_percent),
                "gstin": cfg.gstin,
                "is_tax_inclusive": cfg.is_tax_inclusive,
            },
            status=status.HTTP_200_OK,
        )
