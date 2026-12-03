"""Application use case for registering/updating consumer push notification devices."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID

from application.common.uow import UnitOfWork
from domain.accounts.favorites import validate_device_registration


@dataclass(frozen=True)
class DeviceRecord:
    id: UUID
    tenant_id: UUID
    user_id: UUID
    push_token: str
    platform: str
    is_active: bool
    updated_at: datetime


class DeviceRepository(Protocol):
    def upsert_device(
        self,
        *,
        tenant_id: UUID,
        user_id: UUID,
        push_token: str,
        platform: str,
        now_utc: datetime,
    ) -> DeviceRecord: ...


@dataclass(frozen=True)
class RegisterDeviceCommand:
    tenant_id: UUID
    user_id: UUID
    push_token: str
    platform: str


class RegisterDeviceUseCase:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        repo: DeviceRepository,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._repo = repo
        self._clock = clock or (lambda: datetime.now(UTC))

    def execute(self, cmd: RegisterDeviceCommand) -> DeviceRecord:
        token, platform = validate_device_registration(
            push_token=cmd.push_token,
            platform=cmd.platform,
        )
        now_utc = self._clock()
        with self._uow_factory():
            return self._repo.upsert_device(
                tenant_id=cmd.tenant_id,
                user_id=cmd.user_id,
                push_token=token,
                platform=platform,
                now_utc=now_utc,
            )
