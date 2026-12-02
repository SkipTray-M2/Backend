"""Application use cases for canteen pickup tokens and verification."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Callable
from uuid import UUID

from application.common.uow import UnitOfWork
from application.pickups.ports import PickupRepository
from domain.common.exceptions import (
    ForbiddenDomainException,
    NotFoundDomainException,
    ValidationDomainException,
)
from domain.pickups.policies import (
    PickupActor,
    assert_active_actor,
    can_operate_canteen,
    generate_signed_qr_payload,
    generate_unique_otp,
)


class IssuePickupTokenUseCase:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        repo: PickupRepository,
        secret_key: str,
    ) -> None:
        self._uow_factory = uow_factory
        self._repo = repo
        self._secret_key = secret_key

    def execute(
        self,
        *,
        actor: PickupActor,
        order_id: UUID,
        ttl_minutes: int = 30,
        request_tenant_id: UUID | None = None,
    ) -> Any:
        now = datetime.now(timezone.utc)
        assert_active_actor(actor, request_tenant_id=request_tenant_id, now=now)

        if ttl_minutes <= 0:
            raise ValidationDomainException("TTL must be greater than zero.")

        with self._uow_factory():
            order = self._repo.get_order_for_update(order_id=order_id, tenant_id=actor.tenant_id)
            if order is None:
                raise NotFoundDomainException("Order not found in your tenant.")

            if not can_operate_canteen(actor, order.canteen_id, tenant_id=actor.tenant_id):
                raise ForbiddenDomainException(
                    "You are not authorized to issue pickup tokens for this canteen."
                )

            if order.status != "READY_FOR_PICKUP":
                raise ValidationDomainException(
                    f"Cannot issue pickup token while order status is '{order.status}'. "
                    "Order must be READY_FOR_PICKUP."
                )

            expires_at = now + timedelta(minutes=ttl_minutes)
            otp_code = generate_unique_otp(self._repo.get_active_otps(canteen_id=order.canteen_id))
            qr_payload = generate_signed_qr_payload(
                secret_key=self._secret_key,
                tenant_id=order.tenant_id,
                canteen_id=order.canteen_id,
                order_id=order.id,
                otp_code=otp_code,
            )

            existing = self._repo.get_token_by_order(
                order_id=order.id,
                tenant_id=order.tenant_id,
                for_update=True,
            )
            if existing and existing.status == "VERIFIED":
                raise ValidationDomainException("Pickup token for this order has already been verified.")

            saved = self._repo.upsert_issued_token(
                existing_token_id=existing.id if existing else None,
                tenant_id=order.tenant_id,
                canteen_id=order.canteen_id,
                order_id=order.id,
                otp_code=otp_code,
                qr_payload=qr_payload,
                expires_at=expires_at,
            )
            verb = "Refreshed" if existing else "Issued"
            self._repo.log_audit(
                tenant_id=order.tenant_id,
                pickup_token_id=saved.id,
                actor_id=actor.id,
                action="ISSUED",
                notes=f"{verb} pickup token (OTP {otp_code}, expires {expires_at.isoformat()}).",
            )
            return saved.raw_model


class GetStudentPickupTokenUseCase:
    def __init__(self, uow_factory: Callable[[], UnitOfWork], repo: PickupRepository) -> None:
        self._uow_factory = uow_factory
        self._repo = repo

    def execute(
        self,
        *,
        actor: PickupActor,
        order_id: UUID,
        request_tenant_id: UUID | None = None,
    ) -> Any:
        now = datetime.now(timezone.utc)
        assert_active_actor(actor, request_tenant_id=request_tenant_id, now=now)

        if actor.role not in ("STUDENT", "TEACHER"):
            raise ForbiddenDomainException("Only students or teachers can retrieve their pickup tokens.")

        with self._uow_factory():
            order = self._repo.get_order(order_id=order_id, tenant_id=actor.tenant_id)
            if order is None:
                raise NotFoundDomainException("Order not found.")

            if str(order.user_id) != str(actor.id):
                raise ForbiddenDomainException("You can only view pickup tokens for your own orders.")

            token = self._repo.get_token_by_order(
                order_id=order.id,
                tenant_id=actor.tenant_id,
                for_update=True,
            )
            if token is None:
                raise NotFoundDomainException("No pickup token has been issued for this order yet.")

            if token.status == "ACTIVE" and now > token.expires_at:
                token = self._repo.mark_token_expired(token_id=token.id)
                self._repo.log_audit(
                    tenant_id=token.tenant_id,
                    pickup_token_id=token.id,
                    actor_id=actor.id,
                    action="EXPIRED",
                    notes="Token automatically marked EXPIRED upon customer retrieval.",
                )

            return token.raw_model


class VerifyPickupTokenUseCase:
    def __init__(self, uow_factory: Callable[[], UnitOfWork], repo: PickupRepository) -> None:
        self._uow_factory = uow_factory
        self._repo = repo

    def execute(
        self,
        *,
        actor: PickupActor,
        canteen_id: UUID,
        otp_code: str = "",
        qr_payload: str = "",
        request_tenant_id: UUID | None = None,
    ) -> Any:
        now = datetime.now(timezone.utc)
        assert_active_actor(actor, request_tenant_id=request_tenant_id, now=now)

        otp_code = (otp_code or "").strip()
        qr_payload = (qr_payload or "").strip()
        if not otp_code and not qr_payload:
            raise ValidationDomainException("Provide either 'otp_code' or 'qr_payload' to verify pickup.")

        if not self._repo.canteen_exists(canteen_id=canteen_id, tenant_id=actor.tenant_id):
            raise NotFoundDomainException("Canteen not found in your tenant.")

        if not can_operate_canteen(actor, canteen_id, tenant_id=actor.tenant_id):
            raise ForbiddenDomainException("You are not authorized to verify pickups at this canteen.")

        rejection_error: str | None = None
        result_model: Any = None

        with self._uow_factory():
            token = self._repo.get_token_for_verification(
                tenant_id=actor.tenant_id,
                canteen_id=canteen_id,
                otp_code=otp_code,
                qr_payload=qr_payload,
            )
            if token is None:
                raise NotFoundDomainException("Invalid pickup token or OTP for this canteen.")

            if token.status == "VERIFIED":
                self._repo.log_audit(
                    tenant_id=token.tenant_id,
                    pickup_token_id=token.id,
                    actor_id=actor.id,
                    action="FAILED_ATTEMPT",
                    notes="Verification rejected: token was already verified.",
                )
                rejection_error = "This pickup token has already been verified."
            elif token.status == "CANCELLED":
                self._repo.log_audit(
                    tenant_id=token.tenant_id,
                    pickup_token_id=token.id,
                    actor_id=actor.id,
                    action="FAILED_ATTEMPT",
                    notes="Verification rejected: token is cancelled.",
                )
                rejection_error = "This pickup token has been cancelled."
            elif token.status == "EXPIRED" or now > token.expires_at:
                if token.status != "EXPIRED":
                    token = self._repo.mark_token_expired(token_id=token.id)
                self._repo.log_audit(
                    tenant_id=token.tenant_id,
                    pickup_token_id=token.id,
                    actor_id=actor.id,
                    action="EXPIRED",
                    notes=f"Verification rejected: token expired at {token.expires_at.isoformat()}.",
                )
                rejection_error = "This pickup token has expired. Please reissue a new token."
            else:
                order = self._repo.get_order_for_update(
                    order_id=token.order_id,
                    tenant_id=token.tenant_id,
                )
                if order is None or order.status != "READY_FOR_PICKUP":
                    current_status = order.status if order else "UNKNOWN"
                    self._repo.log_audit(
                        tenant_id=token.tenant_id,
                        pickup_token_id=token.id,
                        actor_id=actor.id,
                        action="FAILED_ATTEMPT",
                        notes=f"Verification rejected: underlying order status is '{current_status}'.",
                    )
                    rejection_error = (
                        f"Cannot complete pickup because order status is '{current_status}'."
                    )
                else:
                    verified = self._repo.mark_token_verified(
                        token_id=token.id,
                        verified_at=now,
                        verified_by_id=actor.id,
                    )
                    self._repo.mark_order_completed(order_id=order.id)
                    self._repo.log_audit(
                        tenant_id=token.tenant_id,
                        pickup_token_id=token.id,
                        actor_id=actor.id,
                        action="VERIFIED",
                        notes=f"Pickup verified at counter; order {order.order_number} marked COMPLETED.",
                    )
                    result_model = verified.raw_model

        if rejection_error is not None:
            raise ValidationDomainException(rejection_error)

        return result_model


class GetCanteenPickupQueueUseCase:
    def __init__(self, repo: PickupRepository) -> None:
        self._repo = repo

    def execute(
        self,
        *,
        actor: PickupActor,
        canteen_id: UUID,
        request_tenant_id: UUID | None = None,
    ) -> list[Any]:
        now = datetime.now(timezone.utc)
        assert_active_actor(actor, request_tenant_id=request_tenant_id, now=now)

        if not self._repo.canteen_exists(canteen_id=canteen_id, tenant_id=actor.tenant_id):
            raise NotFoundDomainException("Canteen not found in your tenant.")

        if not can_operate_canteen(actor, canteen_id, tenant_id=actor.tenant_id):
            raise ForbiddenDomainException("You are not authorized to view this canteen's pickup queue.")

        return self._repo.list_active_queue(
            tenant_id=actor.tenant_id,
            canteen_id=canteen_id,
            now=now,
        )
