"""Use case for constant-time HMAC OTP verification at counter handover."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol
from uuid import UUID

from application.common.uow import UnitOfWork
from domain.common.exceptions import DomainException
from domain.orders.otp_verifier import verify_otp_hmac


class HandoverError(DomainException):
    """Base domain exception for Cryptographic Counter Handover use cases."""

    def __init__(
        self,
        code: str,
        message: str,
        http_status: int = 400,
        extra: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, code=code, http_status=http_status, extra=extra)


@dataclass(frozen=True)
class HandoverActor:
    user_id: UUID
    tenant_id: UUID
    canteen_id: UUID | None
    role: str
    ip_address: str | None = None


@dataclass(frozen=True)
class OrderSnapshot:
    id: UUID
    tenant_id: UUID
    canteen_id: UUID
    status: str
    collected_at: datetime | None = None
    otp_used_at: datetime | None = None


@dataclass(frozen=True)
class OtpChallengeSnapshot:
    id: UUID
    order_id: UUID
    otp_hash: str
    status: str
    attempts: int
    max_attempts: int
    expires_at: datetime


class OrderHandoverRepository(Protocol):
    """Port for locking and updating orders, OTP challenges, overrides, and audit logs."""

    def get_order_for_update(self, order_id: UUID) -> OrderSnapshot | None: ...

    def get_active_challenge_for_update(
        self, order_id: UUID
    ) -> OtpChallengeSnapshot | None:
        """Return latest ACTIVE or LOCKED challenge for the order with row lock."""

    def get_latest_challenge_for_update(
        self, order_id: UUID
    ) -> OtpChallengeSnapshot | None: ...

    def list_ready_challenges_for_canteen(
        self, *, canteen_id: UUID, tenant_id: UUID
    ) -> list[OtpChallengeSnapshot]: ...

    def mark_order_collected(
        self,
        order_id: UUID,
        *,
        collected_at: datetime,
        otp_used_at: datetime | None,
    ) -> OrderSnapshot: ...

    def mark_challenge_verified(
        self,
        challenge_id: UUID,
        *,
        verified_at: datetime,
        verified_by: UUID,
    ) -> OtpChallengeSnapshot: ...

    def update_challenge_attempts(
        self,
        challenge_id: UUID,
        *,
        attempts: int,
        status: str,
    ) -> OtpChallengeSnapshot: ...

    def insert_collection_override(
        self,
        *,
        order_id: UUID,
        tenant_id: UUID,
        canteen_id: UUID,
        actor_id: UUID,
        reason: str,
        created_at: datetime,
    ) -> None: ...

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


def ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def assert_order_canteen_access(order: OrderSnapshot, actor: HandoverActor) -> None:
    if (
        actor.canteen_id is None
        or order.tenant_id != actor.tenant_id
        or order.canteen_id != actor.canteen_id
    ):
        raise HandoverError(
            "FORBIDDEN_CANTEEN_ACCESS",
            "You do not have permission to manage orders for this canteen.",
            http_status=403,
        )


@dataclass(frozen=True)
class VerifyPickupCommand:
    order_id: UUID | None
    otp_code: str
    actor: HandoverActor
    preview_only: bool = False


@dataclass(frozen=True)
class VerifyPickupResult:
    order_id: UUID
    status: str
    collected_at: datetime | None = None
    otp_used_at: datetime | None = None


class VerifyPickup:
    """
    Cryptographic OTP pickup verification:
    - Locks order & active OTP challenge via select_for_update()
    - Constant-time HMAC-SHA256 verification
    - On match: marks COLLECTED & VERIFIED, logs VERIFICATION_SUCCESS
    - On mismatch: commits attempt increment (locking at >= max_attempts),
      logs VERIFICATION_FAILED / OTP_LOCKED, and raises 422 or 423 after commit
    """

    LOCKOUT_THRESHOLD = 5

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        repo: OrderHandoverRepository,
        secret_key: str | bytes,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._repo = repo
        self._secret_key = secret_key
        self._clock = clock or (lambda: datetime.now(UTC))

    def _resolve_order_by_otp(self, cmd: VerifyPickupCommand, now_utc: datetime) -> UUID:
        if cmd.actor.canteen_id is None:
            raise HandoverError(
                "FORBIDDEN_CANTEEN_ACCESS",
                "You do not have permission to manage orders for this canteen.",
                http_status=403,
            )

        candidates = self._repo.list_ready_challenges_for_canteen(
            canteen_id=cmd.actor.canteen_id,
            tenant_id=cmd.actor.tenant_id,
        )
        active_matches: list[OtpChallengeSnapshot] = []
        expired_match = False

        for candidate in candidates:
            max_attempts = candidate.max_attempts or self.LOCKOUT_THRESHOLD
            if candidate.status != "ACTIVE" or candidate.attempts >= max_attempts:
                continue
            if verify_otp_hmac(
                secret_key=self._secret_key,
                stored_otp_hash=candidate.otp_hash,
                order_id=candidate.order_id,
                submitted_otp=cmd.otp_code,
            ):
                if now_utc > ensure_utc(candidate.expires_at):
                    expired_match = True
                else:
                    active_matches.append(candidate)

        if len(active_matches) > 1:
            raise HandoverError(
                "AMBIGUOUS_OTP",
                "Multiple ready orders match this OTP. Select the order from Ready at Counter or scan its QR code.",
                http_status=409,
            )
        if not active_matches:
            if expired_match:
                raise HandoverError(
                    "OTP_EXPIRED",
                    "This OTP has expired. Ask the customer to request a new code.",
                    http_status=410,
                )
            raise HandoverError(
                "INVALID_OTP",
                "No ready order matched this 6-digit OTP.",
                http_status=422,
            )
        return active_matches[0].order_id

    def execute(self, cmd: VerifyPickupCommand) -> VerifyPickupResult:
        now_utc = ensure_utc(self._clock())
        post_commit_error: HandoverError | None = None
        result: VerifyPickupResult | None = None

        with self._uow_factory():
            target_order_id = (
                cmd.order_id
                if cmd.order_id is not None
                else self._resolve_order_by_otp(cmd, now_utc)
            )
            order = self._repo.get_order_for_update(target_order_id)
            if order is None:
                raise HandoverError(
                    "ORDER_NOT_FOUND",
                    f"Order {target_order_id} was not found.",
                    http_status=404,
                )

            assert_order_canteen_access(order, cmd.actor)

            if order.status != "READY":
                raise HandoverError(
                    "INVALID_ORDER_STATUS",
                    f"Order must be READY for pickup verification (current: {order.status}).",
                    http_status=409,
                )

            challenge = self._repo.get_active_challenge_for_update(order.id)
            if challenge is None:
                raise HandoverError(
                    "NO_ACTIVE_OTP_CHALLENGE",
                    "No active OTP challenge exists for this order.",
                    http_status=404,
                )

            max_attempts = challenge.max_attempts or self.LOCKOUT_THRESHOLD
            if challenge.status == "LOCKED" or challenge.attempts >= max_attempts:
                raise HandoverError(
                    "OTP_LOCKED",
                    "OTP verification is locked due to too many failed attempts.",
                    http_status=423,
                )

            if challenge.status != "ACTIVE":
                raise HandoverError(
                    "INVALID_OTP_STATUS",
                    f"OTP challenge is not active (status: {challenge.status}).",
                    http_status=409,
                )

            if now_utc > ensure_utc(challenge.expires_at):
                raise HandoverError(
                    "OTP_EXPIRED",
                    "This OTP has expired. Ask the customer to request a new code.",
                    http_status=410,
                )

            is_valid = verify_otp_hmac(
                secret_key=self._secret_key,
                stored_otp_hash=challenge.otp_hash,
                order_id=order.id,
                submitted_otp=cmd.otp_code,
            )

            if is_valid:
                if cmd.preview_only:
                    result = VerifyPickupResult(
                        order_id=order.id,
                        status=order.status,
                    )
                else:
                    updated_order = self._repo.mark_order_collected(
                        order.id,
                        collected_at=now_utc,
                        otp_used_at=now_utc,
                    )
                    self._repo.mark_challenge_verified(
                        challenge.id,
                        verified_at=now_utc,
                        verified_by=cmd.actor.user_id,
                    )
                    self._repo.log_security_audit(
                        order_id=order.id,
                        tenant_id=order.tenant_id,
                        canteen_id=order.canteen_id,
                        actor_id=cmd.actor.user_id,
                        action_type="VERIFICATION_SUCCESS",
                        attempt_count=challenge.attempts,
                        ip_address=cmd.actor.ip_address,
                        metadata={"challenge_id": str(challenge.id)},
                        created_at=now_utc,
                    )
                    result = VerifyPickupResult(
                        order_id=updated_order.id,
                        status=updated_order.status,
                        collected_at=now_utc,
                        otp_used_at=now_utc,
                    )
            else:
                new_attempts = challenge.attempts + 1
                is_now_locked = new_attempts >= max_attempts
                new_status = "LOCKED" if is_now_locked else "ACTIVE"
                self._repo.update_challenge_attempts(
                    challenge.id,
                    attempts=new_attempts,
                    status=new_status,
                )
                self._repo.log_security_audit(
                    order_id=order.id,
                    tenant_id=order.tenant_id,
                    canteen_id=order.canteen_id,
                    actor_id=cmd.actor.user_id,
                    action_type="OTP_LOCKED"
                    if is_now_locked
                    else "VERIFICATION_FAILED",
                    attempt_count=new_attempts,
                    ip_address=cmd.actor.ip_address,
                    metadata={
                        "challenge_id": str(challenge.id),
                        "attempts": new_attempts,
                        "max_attempts": max_attempts,
                    },
                    created_at=now_utc,
                )
                if is_now_locked:
                    post_commit_error = HandoverError(
                        "OTP_LOCKED",
                        "Maximum OTP attempts exceeded. Challenge is now locked.",
                        http_status=423,
                    )
                else:
                    attempts_remaining = max(0, max_attempts - new_attempts)
                    post_commit_error = HandoverError(
                        "INVALID_OTP",
                        "Invalid OTP code.",
                        http_status=422,
                        extra={"attempts_remaining": attempts_remaining},
                    )

        # Raised outside `with self._uow_factory():` so the attempt increment & audit log commit.
        if post_commit_error is not None:
            raise post_commit_error

        assert result is not None
        return result
