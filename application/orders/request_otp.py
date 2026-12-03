"""Application use case for PRD 1B Consumer Ephemeral Collection OTP Generation."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from uuid import UUID

from application.common.uow import UnitOfWork
from application.orders.place_order import OrderDetailDTO
from application.orders.verify_pickup import OtpChallengeSnapshot
from domain.common.exceptions import (
    DomainException,
    ForbiddenDomainException,
    NotFoundDomainException,
)
from domain.orders.otp_verifier import generate_otp_and_hash

OTP_TTL_MINUTES = 5
OTP_RESEND_COOLDOWN_SECONDS = 60
OTP_MAX_ATTEMPTS = 5


class RequestCollectionOTPRepository(Protocol):
    def get_order_for_update(self, order_id: UUID) -> OrderDetailDTO | None: ...

    def get_latest_challenge_with_cooldown_for_update(
        self, order_id: UUID
    ) -> tuple[OtpChallengeSnapshot, datetime] | None:
        """Return (challenge_snapshot, resend_available_at) for latest challenge."""

    def supersede_active_challenges(self, order_id: UUID) -> None: ...

    def create_otp_challenge(
        self,
        *,
        order_id: UUID,
        user_id: UUID,
        tenant_id: UUID,
        canteen_id: UUID,
        otp_hash: str,
        expires_at: datetime,
        resend_available_at: datetime,
        max_attempts: int,
    ) -> UUID: ...

    def log_security_audit(
        self,
        *,
        order_id: UUID,
        tenant_id: UUID,
        canteen_id: UUID,
        actor_id: UUID,
        action_type: str,
        attempt_count: int,
        ip_address: str | None,
        metadata: dict[str, Any] | None,
        created_at: datetime,
    ) -> None: ...


@dataclass(frozen=True)
class RequestCollectionOTPResult:
    order_id: UUID
    otp_code: str
    qr_payload: str
    expires_at: datetime
    resend_available_at: datetime


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


class RequestCollectionOTP:
    """
    Generate a 6-digit ephemeral OTP + salted HMAC hash for a READY order.
    Enforces 5-attempt lockout (423 OTP_LOCKED) and 60s resend cooldown (429 OTP_COOLDOWN).
    """

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        repo: RequestCollectionOTPRepository,
        secret_key: str | bytes,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._repo = repo
        self._secret_key = secret_key
        self._clock = clock or (lambda: datetime.now(UTC))

    def execute(
        self,
        *,
        order_id: UUID,
        user_id: UUID,
        tenant_id: UUID,
        ip_address: str | None = None,
    ) -> RequestCollectionOTPResult:
        now_utc = _ensure_utc(self._clock())

        with self._uow_factory():
            order = self._repo.get_order_for_update(order_id)
            if order is None:
                raise NotFoundDomainException(
                    "Order not found.", code="ORDER_NOT_FOUND"
                )
            if order.user_id != user_id or order.tenant_id != tenant_id:
                raise ForbiddenDomainException(
                    "You can only request pickup OTPs for your own orders."
                )
            if order.status != "READY":
                raise DomainException(
                    f"OTP is only available when order is READY (current: {order.status}).",
                    code="INVALID_ORDER_STATUS",
                    http_status=409,
                )

            latest = self._repo.get_latest_challenge_with_cooldown_for_update(order.id)
            if latest is not None:
                challenge, resend_available_at = latest
                max_attempts = challenge.max_attempts or OTP_MAX_ATTEMPTS
                if challenge.status == "LOCKED" or challenge.attempts >= max_attempts:
                    raise DomainException(
                        "OTP verification is locked. Contact canteen admin to reset.",
                        code="OTP_LOCKED",
                        http_status=423,
                    )
                if (
                    challenge.status == "ACTIVE"
                    and _ensure_utc(resend_available_at) > now_utc
                ):
                    raise DomainException(
                        "Please wait before requesting a new OTP.",
                        code="OTP_COOLDOWN",
                        http_status=429,
                        extra={
                            "resend_available_at": _ensure_utc(
                                resend_available_at
                            ).isoformat()
                        },
                    )

            self._repo.supersede_active_challenges(order.id)

            otp_code, otp_hash = generate_otp_and_hash(
                self._secret_key,
                order_id=order.id,
            )
            expires_at = now_utc + timedelta(minutes=OTP_TTL_MINUTES)
            resend_at = now_utc + timedelta(seconds=OTP_RESEND_COOLDOWN_SECONDS)

            challenge_id = self._repo.create_otp_challenge(
                order_id=order.id,
                user_id=user_id,
                tenant_id=order.tenant_id,
                canteen_id=order.canteen_id,
                otp_hash=otp_hash,
                expires_at=expires_at,
                resend_available_at=resend_at,
                max_attempts=OTP_MAX_ATTEMPTS,
            )
            self._repo.log_security_audit(
                order_id=order.id,
                tenant_id=order.tenant_id,
                canteen_id=order.canteen_id,
                actor_id=user_id,
                action_type="OTP_GENERATED",
                attempt_count=0,
                ip_address=ip_address,
                metadata={"challenge_id": str(challenge_id)},
                created_at=now_utc,
            )

        qr_payload = json.dumps({"order_id": str(order.id), "otp_code": otp_code})
        return RequestCollectionOTPResult(
            order_id=order.id,
            otp_code=otp_code,
            qr_payload=qr_payload,
            expires_at=expires_at,
            resend_available_at=resend_at,
        )
