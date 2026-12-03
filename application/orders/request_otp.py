"""Pickup OTP issuance use case (PRD 1B — Dev 2)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Callable
from uuid import UUID

from application.common.uow import UnitOfWork
from application.orders.consumer_use_cases import (
    RequestCollectionOTPUseCase as _SharedRequestCollectionOTPUseCase,
)
from application.ports import AuditLogRepository, OrderRepository
from domain.orders.otp_generator import ensure_valid_otp_secret

__all__ = ["RequestCollectionOTPUseCase"]


class RequestCollectionOTPUseCase:
    """Issue an ephemeral 6-digit collection OTP for a READY order inside a Unit of Work."""

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        order_repo: OrderRepository,
        audit_repo: AuditLogRepository,
        otp_secret: str,
    ) -> None:
        validated_secret = ensure_valid_otp_secret(otp_secret)
        self._delegate = _SharedRequestCollectionOTPUseCase(
            uow_factory=uow_factory,
            order_repo=order_repo,
            audit_repo=audit_repo,
            otp_secret=validated_secret,
        )

    def execute(
        self,
        *,
        tenant_id: UUID,
        user_id: UUID,
        order_id: UUID,
        ip_address: str | None = None,
        now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        return self._delegate.execute(
            tenant_id=tenant_id,
            user_id=user_id,
            order_id=order_id,
            ip_address=ip_address,
            now_utc=now_utc,
        )
