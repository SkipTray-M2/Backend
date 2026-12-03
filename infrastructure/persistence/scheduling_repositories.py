"""Django ORM repository for PRD 1B Canteen Slot & Queue queries."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from uuid import UUID

from django.db.models import Count

from application.canteens.scheduling_queries import CanteenScope
from domain.canteens.scheduling import IST_TZ, ActiveQueueOrder, LunchSlotConfigData
from infrastructure.persistence.models import (
    PublicCanteen,
    PublicConsumerOrder,
    PublicLunchSlotConfig,
)

COUNTABLE_SLOT_STATUSES = ("PLACED", "ACCEPTED", "PREPARING", "READY", "COLLECTED")
QUEUE_ACTIVE_STATUSES = ("PLACED", "ACCEPTED", "PREPARING", "READY")


def _to_slot_config_data(row: PublicLunchSlotConfig) -> LunchSlotConfigData:
    return LunchSlotConfigData(
        service_start_time=row.service_start_time,
        service_end_time=row.service_end_time,
        slot_duration_minutes=int(row.slot_duration_minutes),
        min_notice_minutes=int(row.min_notice_minutes),
        is_lunch_enabled=bool(row.is_lunch_enabled),
        is_sunday_closed=bool(row.is_sunday_closed),
        disabled_slots=tuple(str(x) for x in (row.disabled_slots or [])),
        slot_capacities={
            str(k): int(v) for k, v in (row.slot_capacities or {}).items()
        },
        custom_slots=tuple(row.custom_slots or []),
        default_prep_time_minutes=int(row.default_prep_time_minutes or 10),
        max_concurrent_orders=int(row.max_concurrent_orders or 15),
        order_cutoff_minutes=int(row.order_cutoff_minutes or 15),
        slot_mode=str(row.slot_mode or "FIXED"),
    )


class DjangoCanteenSchedulingRepository:
    def get_canteen(self, canteen_id: UUID) -> CanteenScope | None:
        row = PublicCanteen.objects.filter(id=canteen_id).first()
        if row is None:
            return None
        return CanteenScope(
            id=row.id, tenant_id=row.tenant_id, is_active=bool(row.is_active)
        )

    def get_slot_config(self, canteen_id: UUID) -> LunchSlotConfigData | None:
        row = PublicLunchSlotConfig.objects.filter(canteen_id=canteen_id).first()
        return _to_slot_config_data(row) if row is not None else None

    def get_slot_order_counts(
        self, canteen_id: UUID, target_date: date
    ) -> dict[str, int]:
        start_ist = datetime.combine(target_date, time.min, tzinfo=IST_TZ)
        end_ist = start_ist + timedelta(days=1)
        rows = (
            PublicConsumerOrder.objects.filter(
                canteen_id=canteen_id,
                status__in=COUNTABLE_SLOT_STATUSES,
                requested_pickup_time__gte=start_ist,
                requested_pickup_time__lt=end_ist,
            )
            .values("pickup_time")
            .annotate(total=Count("id"))
        )
        return {str(r["pickup_time"]): int(r["total"]) for r in rows}

    def get_active_orders_for_queue(self, canteen_id: UUID) -> list[ActiveQueueOrder]:
        rows = PublicConsumerOrder.objects.filter(
            canteen_id=canteen_id,
            status__in=QUEUE_ACTIVE_STATUSES,
        ).only(
            "status",
            "estimated_prep_duration_minutes",
            "preparation_started_at",
            "target_ready_by_time",
            "pickup_time",
        )
        return [
            ActiveQueueOrder(
                status=r.status,
                estimated_prep_duration_minutes=int(
                    r.estimated_prep_duration_minutes or 10
                ),
                preparation_started_at=r.preparation_started_at,
                target_ready_by_time=r.target_ready_by_time,
                pickup_time=r.pickup_time,
            )
            for r in rows
        ]
