"""Django ORM repository implementation for pickup tokens."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from application.pickups.ports import OrderSnapshot, PickupRepository, PickupTokenSnapshot
from canteens.models import Canteen
from orders.models import Order
from pickups.models import PickupAuditLog, PickupToken, PickupTokenStatus


def _to_order_snapshot(order: Order) -> OrderSnapshot:
    return OrderSnapshot(
        id=order.id,
        tenant_id=order.tenant_id,
        canteen_id=order.canteen_id,
        user_id=order.user_id,
        order_number=order.order_number,
        status=order.status,
    )


def _to_token_snapshot(token: PickupToken) -> PickupTokenSnapshot:
    return PickupTokenSnapshot(
        id=token.id,
        tenant_id=token.tenant_id,
        canteen_id=token.canteen_id,
        order_id=token.order_id,
        otp_code=token.otp_code,
        qr_payload=token.qr_payload,
        status=token.status,
        expires_at=token.expires_at,
        raw_model=token,
    )


class DjangoPickupRepository(PickupRepository):
    def get_order_for_update(self, *, order_id: UUID, tenant_id: UUID) -> OrderSnapshot | None:
        order = (
            Order.objects.select_for_update()
            .select_related("canteen", "tenant")
            .filter(id=order_id, tenant_id=tenant_id)
            .first()
        )
        return _to_order_snapshot(order) if order else None

    def get_order(self, *, order_id: UUID, tenant_id: UUID) -> OrderSnapshot | None:
        order = Order.objects.filter(id=order_id, tenant_id=tenant_id).first()
        return _to_order_snapshot(order) if order else None

    def canteen_exists(self, *, canteen_id: UUID, tenant_id: UUID) -> bool:
        return Canteen.objects.filter(id=canteen_id, tenant_id=tenant_id).exists()

    def get_active_otps(self, *, canteen_id: UUID) -> list[str]:
        return list(
            PickupToken.objects.filter(
                canteen_id=canteen_id,
                status=PickupTokenStatus.ACTIVE,
            ).values_list("otp_code", flat=True)
        )

    def get_token_by_order(
        self,
        *,
        order_id: UUID,
        tenant_id: UUID,
        for_update: bool = False,
    ) -> PickupTokenSnapshot | None:
        qs = PickupToken.objects.filter(order_id=order_id, tenant_id=tenant_id)
        if for_update:
            qs = qs.select_for_update().select_related("order", "canteen")
        token = qs.first()
        return _to_token_snapshot(token) if token else None

    def get_token_for_verification(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        otp_code: str = "",
        qr_payload: str = "",
    ) -> PickupTokenSnapshot | None:
        base_qs = PickupToken.objects.select_for_update().select_related("order", "canteen").filter(
            tenant_id=tenant_id,
            canteen_id=canteen_id,
        )
        if qr_payload:
            token = base_qs.filter(qr_payload=qr_payload).first()
        else:
            token = (
                base_qs.filter(otp_code=otp_code, status=PickupTokenStatus.ACTIVE).first()
                or base_qs.filter(otp_code=otp_code).order_by("-created_at").first()
            )
        return _to_token_snapshot(token) if token else None

    def upsert_issued_token(
        self,
        *,
        existing_token_id: UUID | None,
        tenant_id: UUID,
        canteen_id: UUID,
        order_id: UUID,
        otp_code: str,
        qr_payload: str,
        expires_at: datetime,
    ) -> PickupTokenSnapshot:
        if existing_token_id is not None:
            token = PickupToken.objects.select_related("order", "canteen").get(id=existing_token_id)
            token.otp_code = otp_code
            token.qr_payload = qr_payload
            token.status = PickupTokenStatus.ACTIVE
            token.expires_at = expires_at
            token.verified_at = None
            token.verified_by = None
            token.save(
                update_fields=[
                    "otp_code",
                    "qr_payload",
                    "status",
                    "expires_at",
                    "verified_at",
                    "verified_by",
                    "updated_at",
                ]
            )
            return _to_token_snapshot(token)

        token = PickupToken.objects.create(
            tenant_id=tenant_id,
            canteen_id=canteen_id,
            order_id=order_id,
            otp_code=otp_code,
            qr_payload=qr_payload,
            status=PickupTokenStatus.ACTIVE,
            expires_at=expires_at,
        )
        return _to_token_snapshot(token)

    def mark_token_expired(self, *, token_id: UUID) -> PickupTokenSnapshot:
        token = PickupToken.objects.select_related("order", "canteen").get(id=token_id)
        token.status = PickupTokenStatus.EXPIRED
        token.save(update_fields=["status", "updated_at"])
        return _to_token_snapshot(token)

    def mark_token_verified(
        self,
        *,
        token_id: UUID,
        verified_at: datetime,
        verified_by_id: UUID,
    ) -> PickupTokenSnapshot:
        token = PickupToken.objects.select_related("order", "canteen").get(id=token_id)
        token.status = PickupTokenStatus.VERIFIED
        token.verified_at = verified_at
        token.verified_by_id = verified_by_id
        token.save(update_fields=["status", "verified_at", "verified_by", "updated_at"])
        return _to_token_snapshot(token)

    def mark_order_completed(self, *, order_id: UUID) -> None:
        Order.objects.filter(id=order_id).update(status="COMPLETED")

    def log_audit(
        self,
        *,
        tenant_id: UUID,
        pickup_token_id: UUID,
        actor_id: UUID | None,
        action: str,
        notes: str,
    ) -> None:
        PickupAuditLog.objects.create(
            tenant_id=tenant_id,
            pickup_token_id=pickup_token_id,
            actor_id=actor_id,
            action=action,
            notes=notes,
        )

    def list_active_queue(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        now: datetime,
    ) -> list[Any]:
        return list(
            PickupToken.objects.select_related("order", "order__user", "canteen")
            .filter(
                tenant_id=tenant_id,
                canteen_id=canteen_id,
                status=PickupTokenStatus.ACTIVE,
                expires_at__gt=now,
            )
            .order_by("created_at")
        )
