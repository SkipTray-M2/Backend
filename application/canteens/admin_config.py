"""Application use cases for PRD 3B Canteen Schedule & Tax Configuration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from application.canteens.admin_menu import AdminActor, assert_canteen_admin_scope
from application.common.uow import UnitOfWork
from domain.canteens.scheduling import LunchSlotConfigData, validate_schedule_config
from domain.canteens.tax_rules import ValidatedTaxConfig, validate_tax_config


class CanteenConfigRepository(Protocol):
    def get_schedule(self, *, canteen_id: UUID) -> LunchSlotConfigData: ...

    def upsert_schedule(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        config: LunchSlotConfigData,
        now_utc: datetime,
    ) -> LunchSlotConfigData: ...

    def get_tax_config(self, *, canteen_id: UUID) -> ValidatedTaxConfig: ...

    def upsert_tax_config(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        config: ValidatedTaxConfig,
        now_utc: datetime,
    ) -> ValidatedTaxConfig: ...


class GetCanteenSchedule:
    def __init__(self, repo: CanteenConfigRepository) -> None:
        self._repo = repo

    def execute(self, *, actor: AdminActor, canteen_id: UUID) -> LunchSlotConfigData:
        assert_canteen_admin_scope(actor, canteen_id)
        return self._repo.get_schedule(canteen_id=canteen_id)


class UpdateCanteenSchedule:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        repo: CanteenConfigRepository,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._repo = repo
        self._clock = clock or (lambda: datetime.now(UTC))

    def execute(
        self, *, actor: AdminActor, canteen_id: UUID, config: LunchSlotConfigData
    ) -> LunchSlotConfigData:
        assert_canteen_admin_scope(actor, canteen_id)
        validate_schedule_config(config)
        now_utc = self._clock()
        if now_utc.tzinfo is None:
            now_utc = now_utc.replace(tzinfo=UTC)

        with self._uow_factory():
            return self._repo.upsert_schedule(
                tenant_id=actor.tenant_id,
                canteen_id=canteen_id,
                config=config,
                now_utc=now_utc,
            )


class GetCanteenTaxConfig:
    def __init__(self, repo: CanteenConfigRepository) -> None:
        self._repo = repo

    def execute(self, *, actor: AdminActor, canteen_id: UUID) -> ValidatedTaxConfig:
        assert_canteen_admin_scope(actor, canteen_id)
        return self._repo.get_tax_config(canteen_id=canteen_id)


@dataclass(frozen=True)
class UpdateCanteenTaxConfigCommand:
    actor: AdminActor
    canteen_id: UUID
    gst_rate_percent: Decimal | str | int | float
    is_tax_inclusive: bool = True
    gstin: str | None = None


class UpdateCanteenTaxConfig:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        repo: CanteenConfigRepository,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._repo = repo
        self._clock = clock or (lambda: datetime.now(UTC))

    def execute(self, cmd: UpdateCanteenTaxConfigCommand) -> ValidatedTaxConfig:
        assert_canteen_admin_scope(cmd.actor, cmd.canteen_id)
        validated = validate_tax_config(
            gst_rate_percent=cmd.gst_rate_percent,
            is_tax_inclusive=cmd.is_tax_inclusive,
            gstin=cmd.gstin,
        )
        now_utc = self._clock()
        if now_utc.tzinfo is None:
            now_utc = now_utc.replace(tzinfo=UTC)

        with self._uow_factory():
            return self._repo.upsert_tax_config(
                tenant_id=cmd.actor.tenant_id,
                canteen_id=cmd.canteen_id,
                config=validated,
                now_utc=now_utc,
            )
