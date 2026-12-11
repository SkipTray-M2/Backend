"""Django ORM repositories for Dev 4 Quick Menu Controls and Counter Handover."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from application.canteens.tag_special import MenuItemSnapshot
from application.orders.verify_pickup import OrderSnapshot, OtpChallengeSnapshot
from domain.canteens.entities import resolve_effective_special
from infrastructure.persistence.models import (
    PublicHandoverOrder,
    PublicOrderCollectionOverride,
    PublicOrderOtpChallenge,
    PublicOrderSecurityAuditLog,
    PublicQuickMenuItem,
)


def _to_menu_snapshot(row: PublicQuickMenuItem) -> MenuItemSnapshot:
    effective_special, effective_tag = resolve_effective_special(
        is_special=bool(row.is_special),
        special_tag=row.special_tag,
        special_expires_at=row.special_expires_at,
        now_utc=datetime.now(UTC),
    )
    return MenuItemSnapshot(
        id=row.id,
        tenant_id=row.tenant_id,
        canteen_id=row.canteen_id,
        name=row.name,
        is_special=effective_special,
        special_tag=effective_tag,
        special_expires_at=row.special_expires_at,
        is_sold_out=bool(row.is_sold_out),
    )


def _to_order_snapshot(row: PublicHandoverOrder) -> OrderSnapshot:
    return OrderSnapshot(
        id=row.id,
        tenant_id=row.tenant_id,
        canteen_id=row.canteen_id,
        status=row.status,
        collected_at=row.collected_at,
        otp_used_at=row.otp_used_at,
    )


def _to_challenge_snapshot(row: PublicOrderOtpChallenge) -> OtpChallengeSnapshot:
    return OtpChallengeSnapshot(
        id=row.id,
        order_id=row.order_id,
        otp_hash=row.otp_hash or "",
        status=row.status,
        attempts=row.attempts,
        max_attempts=row.max_attempts,
        expires_at=row.expires_at,
    )


class DjangoMenuItemQuickMenuRepository:
    """Repository backed by unmanaged public.menu_items."""

    def get_for_update(self, item_id: UUID) -> MenuItemSnapshot | None:
        row = PublicQuickMenuItem.objects.select_for_update().filter(id=item_id).first()
        return _to_menu_snapshot(row) if row is not None else None

    def update_special(
        self,
        item_id: UUID,
        *,
        is_special: bool,
        special_tag: str | None,
        special_expires_at: datetime | None,
        updated_at: datetime,
    ) -> MenuItemSnapshot:
        PublicQuickMenuItem.objects.filter(id=item_id).update(
            is_special=is_special,
            special_tag=special_tag,
            special_expires_at=special_expires_at,
            updated_at=updated_at,
        )
        return _to_menu_snapshot(PublicQuickMenuItem.objects.get(id=item_id))

    def update_sold_out(
        self,
        item_id: UUID,
        *,
        is_sold_out: bool,
        updated_at: datetime,
    ) -> MenuItemSnapshot:
        PublicQuickMenuItem.objects.filter(id=item_id).update(
            is_sold_out=is_sold_out,
            updated_at=updated_at,
        )
        return _to_menu_snapshot(PublicQuickMenuItem.objects.get(id=item_id))


class DjangoOrderHandoverRepository:
    """Repository backed by unmanaged public.orders, order_otp_challenges, overrides, and audit logs."""

    def get_order_for_update(self, order_id: UUID) -> OrderSnapshot | None:
        row = (
            PublicHandoverOrder.objects.select_for_update().filter(id=order_id).first()
        )
        return _to_order_snapshot(row) if row is not None else None

    def get_active_challenge_for_update(
        self, order_id: UUID
    ) -> OtpChallengeSnapshot | None:
        qs = PublicOrderOtpChallenge.objects.select_for_update().filter(
            order_id=order_id
        )
        active = qs.filter(status="ACTIVE").order_by("-created_at").first()
        if active is not None:
            return _to_challenge_snapshot(active)
        latest = qs.exclude(status="VERIFIED").order_by("-created_at").first()
        return _to_challenge_snapshot(latest) if latest is not None else None

    def get_latest_challenge_for_update(
        self, order_id: UUID
    ) -> OtpChallengeSnapshot | None:
        row = (
            PublicOrderOtpChallenge.objects.select_for_update()
            .filter(order_id=order_id)
            .order_by("-created_at")
            .first()
        )
        return _to_challenge_snapshot(row) if row is not None else None

    def list_ready_challenges_for_canteen(
        self, *, canteen_id: UUID, tenant_id: UUID
    ) -> list[OtpChallengeSnapshot]:
        ready_order_ids = PublicHandoverOrder.objects.filter(
            canteen_id=canteen_id,
            tenant_id=tenant_id,
            status="READY",
        ).values_list("id", flat=True)
        rows = PublicOrderOtpChallenge.objects.filter(
            order_id__in=ready_order_ids,
            status="ACTIVE",
        ).order_by("-created_at")
        latest_by_order: dict[UUID, OtpChallengeSnapshot] = {}
        for row in rows:
            if row.order_id not in latest_by_order:
                latest_by_order[row.order_id] = _to_challenge_snapshot(row)
        return list(latest_by_order.values())

    def mark_order_collected(
        self,
        order_id: UUID,
        *,
        collected_at: datetime,
        otp_used_at: datetime | None,
    ) -> OrderSnapshot:
        update_fields: dict[str, Any] = {
            "status": "COLLECTED",
            "collected_at": collected_at,
        }
        if otp_used_at is not None:
            update_fields["otp_used_at"] = otp_used_at
        PublicHandoverOrder.objects.filter(id=order_id).update(**update_fields)
        return _to_order_snapshot(PublicHandoverOrder.objects.get(id=order_id))

    def mark_challenge_verified(
        self,
        challenge_id: UUID,
        *,
        verified_at: datetime,
        verified_by: UUID,
    ) -> OtpChallengeSnapshot:
        PublicOrderOtpChallenge.objects.filter(id=challenge_id).update(
            status="VERIFIED",
            verified_at=verified_at,
            verified_by=verified_by,
        )
        return _to_challenge_snapshot(
            PublicOrderOtpChallenge.objects.get(id=challenge_id)
        )

    def update_challenge_attempts(
        self,
        challenge_id: UUID,
        *,
        attempts: int,
        status: str,
    ) -> OtpChallengeSnapshot:
        PublicOrderOtpChallenge.objects.filter(id=challenge_id).update(
            attempts=attempts,
            status=status,
        )
        return _to_challenge_snapshot(
            PublicOrderOtpChallenge.objects.get(id=challenge_id)
        )

    def insert_collection_override(
        self,
        *,
        order_id: UUID,
        tenant_id: UUID,
        canteen_id: UUID,
        actor_id: UUID,
        reason: str,
        created_at: datetime,
    ) -> None:
        PublicOrderCollectionOverride.objects.create(
            id=uuid.uuid4(),
            order_id=order_id,
            tenant_id=tenant_id,
            canteen_id=canteen_id,
            overridden_by=actor_id,
            reason=reason,
            created_at=created_at,
        )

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
    ) -> None:
        PublicOrderSecurityAuditLog.objects.create(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            canteen_id=canteen_id,
            order_id=order_id,
            actor_id=actor_id,
            action_type=action_type,
            attempt_count=attempt_count,
            ip_address=ip_address,
            metadata=metadata or {},
            created_at=created_at,
        )
