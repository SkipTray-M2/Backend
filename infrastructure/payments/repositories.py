"""Django ORM repository and unmanaged model for payment intents and stock holds."""

from __future__ import annotations

from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from uuid import UUID

from django.db import IntegrityError, connection, transaction
from django.db.models import Count, F
from django.utils import timezone

from domain.canteens.scheduling import IST
from domain.payments.entities import (
    ACTIVE_HOLD_STATUSES,
    PaymentStatus,
    validate_payment_status_transition,
)
from domain.tenants.entities import ACTIVE_ORDER_STATUSES
from infrastructure.persistence.models import (
    PublicCanteen,
    PublicCanteenTaxConfig,
    PublicInvProduct,
    PublicLunchSlotConfig,
    PublicMenuItem,
    PublicOrder,
    PublicProfile,
)
from infrastructure.persistence.payment_models import (
    PaymentIntentModel,
    PaymentWebhookEventModel,
)


def _lock_qs(queryset, for_update: bool):
    if for_update:
        return queryset.select_for_update()
    return queryset


def _format_rate_2dp(raw_rate: Any) -> str:
    return f"{Decimal(str(raw_rate)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP):.2f}"


def _serialize_intent(obj: PaymentIntentModel) -> dict[str, Any]:
    return {
        "id": obj.id,
        "tenant_id": obj.tenant_id,
        "canteen_id": obj.canteen_id,
        "user_id": obj.user_id,
        "idempotency_key": str(obj.idempotency_key),
        "request_hash": obj.request_hash,
        "cart_snapshot": obj.cart_snapshot,
        "pickup_slot": obj.pickup_slot,
        "subtotal_paise": int(obj.subtotal_paise),
        "gst_rate_percent": _format_rate_2dp(obj.gst_rate_percent),
        "gst_amount_paise": int(obj.gst_amount_paise),
        "amount_paise": int(obj.amount_paise),
        "is_tax_inclusive": bool(obj.is_tax_inclusive),
        "currency": obj.currency,
        "provider": obj.provider,
        "provider_order_id": obj.provider_order_id,
        "payment_session_id": obj.payment_session_id,
        "upi_uri": obj.upi_uri,
        "payment_url": obj.payment_url,
        "status": obj.status,
        "order_id": obj.order_id,
        "transaction_reference_number": obj.transaction_reference_number,
        "expires_at": obj.expires_at,
        "created_at": obj.created_at,
    }


def _serialize_lunch_config(obj: PublicLunchSlotConfig) -> dict[str, Any]:
    return {
        "id": obj.id,
        "canteen_id": obj.canteen_id,
        "is_lunch_enabled": obj.is_lunch_enabled,
        "is_sunday_closed": obj.is_sunday_closed,
        "slot_mode": obj.slot_mode,
        "service_start_time": obj.service_start_time,
        "service_end_time": obj.service_end_time,
        "slot_duration_minutes": obj.slot_duration_minutes,
        "custom_slots": obj.custom_slots or [],
        "disabled_slots": obj.disabled_slots or [],
        "slot_capacities": obj.slot_capacities or {},
        "default_slot_capacity": obj.default_slot_capacity,
        "max_concurrent_orders": obj.max_concurrent_orders,
        "min_notice_minutes": obj.min_notice_minutes,
        "order_cutoff_minutes": obj.order_cutoff_minutes,
        "kitchen_parallelism": obj.kitchen_parallelism,
        "max_items_per_order": obj.max_items_per_order,
    }


def _serialize_menu_item(obj: PublicMenuItem) -> dict[str, Any]:
    return {
        "id": obj.id,
        "tenant_id": obj.tenant_id,
        "canteen_id": obj.canteen_id,
        "name": obj.name,
        "short_description": obj.short_description,
        "veg_non_veg": obj.veg_non_veg,
        "is_sold_out": obj.is_sold_out,
        "is_available": not obj.is_sold_out,
        "price": obj.price,
        "prep_time_minutes": obj.prep_time_minutes,
        "category": obj.category,
        "gst_rate_percent": obj.gst_rate_percent,
        "hsn_code": obj.hsn_code,
        "inv_product_id": obj.inv_product_id,
    }


def _serialize_inv_product(obj: PublicInvProduct) -> dict[str, Any]:
    return {
        "id": obj.id,
        "tenant_id": obj.tenant_id,
        "canteen_id": obj.canteen_id,
        "product_name": obj.product_name,
        "current_stock": int(obj.current_stock or 0),
    }


class DjangoPaymentIntentRepository:
    """Atomic Django ORM repository implementing PaymentIntentRepository."""

    def get_by_idempotency_key(
        self,
        *,
        user_id: UUID,
        idempotency_key: str,
        for_update: bool = False,
    ) -> dict[str, Any] | None:
        qs = _lock_qs(
            PaymentIntentModel.objects.filter(
                user_id=user_id,
                idempotency_key=str(UUID(str(idempotency_key))),
            ),
            for_update,
        )
        obj = qs.first()
        return _serialize_intent(obj) if obj is not None else None

    def get_active_intents_for_user_canteen(
        self,
        user_id: UUID,
        canteen_id: UUID,
        now_utc: datetime,
        *,
        for_update: bool = False,
    ) -> list[dict[str, Any]]:
        """Return unexpired active payment holds for (user_id, canteen_id) in deterministic ID order."""
        # Post-status-alignment, committed pre-payment holds have status PENDING (PRD: INITIATED).
        qs = _lock_qs(
            PaymentIntentModel.objects.filter(
                user_id=user_id,
                canteen_id=canteen_id,
                status=PaymentStatus.PENDING.value,
                expires_at__gt=now_utc,
            ).order_by("id"),
            for_update,
        )
        return [_serialize_intent(obj) for obj in qs]

    def get_by_id(
        self,
        intent_id: UUID,
        *,
        for_update: bool = False,
    ) -> dict[str, Any] | None:
        qs = _lock_qs(PaymentIntentModel.objects.filter(id=intent_id), for_update)
        obj = qs.first()
        return _serialize_intent(obj) if obj is not None else None

    def get_by_provider_order_id(
        self,
        provider_order_id: str,
        *,
        for_update: bool = False,
    ) -> dict[str, Any] | None:
        qs = _lock_qs(
            PaymentIntentModel.objects.filter(provider_order_id=provider_order_id),
            for_update,
        )
        obj = qs.first()
        return _serialize_intent(obj) if obj is not None else None

    def get_by_order_id(
        self,
        order_id: UUID,
        *,
        for_update: bool = False,
    ) -> dict[str, Any] | None:
        if "payment_intents" not in connection.introspection.table_names():
            return None
        qs = _lock_qs(
            PaymentIntentModel.objects.filter(order_id=order_id),
            for_update,
        )
        obj = qs.first()
        return _serialize_intent(obj) if obj is not None else None

    def get_profile_for_checkout(
        self,
        user_id: UUID,
        *,
        for_update: bool = False,
    ) -> dict[str, Any] | None:
        qs = _lock_qs(PublicProfile.objects.filter(id=user_id), for_update)
        profile = qs.first()
        if profile is None:
            return None
        return {
            "id": profile.id,
            "name": profile.name,
            "role": profile.role,
            "strike_count": profile.strike_count,
            "suspended_until": profile.suspended_until,
            "tenant_id": profile.tenant_id,
            "canteen_id": profile.canteen_id,
        }

    def get_canteen_for_checkout(
        self,
        *,
        canteen_id: UUID,
        tenant_id: UUID | None = None,
    ) -> dict[str, Any] | None:
        qs = PublicCanteen.objects.filter(id=canteen_id)
        if tenant_id is not None:
            qs = qs.filter(tenant_id=tenant_id)
        canteen = qs.first()
        if canteen is None:
            return None
        return {
            "id": canteen.id,
            "tenant_id": canteen.tenant_id,
            "name": canteen.name,
            "code": canteen.code,
            "is_active": canteen.is_active,
        }

    def get_lunch_slot_config(
        self,
        canteen_id: UUID,
        *,
        for_update: bool = False,
    ) -> dict[str, Any] | None:
        qs = _lock_qs(PublicLunchSlotConfig.objects.filter(canteen_id=canteen_id), for_update)
        obj = qs.first()
        return _serialize_lunch_config(obj) if obj is not None else None

    def get_tax_config(self, canteen_id: UUID) -> dict[str, Any] | None:
        obj = PublicCanteenTaxConfig.objects.filter(canteen_id=canteen_id).first()
        if obj is None:
            return None
        return {
            "id": obj.id,
            "tenant_id": obj.tenant_id,
            "canteen_id": obj.canteen_id,
            "gst_rate_percent": str(obj.gst_rate_percent),
            "is_tax_inclusive": obj.is_tax_inclusive,
            "gstin": obj.gstin,
        }

    def lock_menu_items(self, item_ids: list[UUID]) -> list[dict[str, Any]]:
        if not item_ids:
            return []
        sorted_ids = sorted(item_ids, key=lambda x: str(x))
        qs = _lock_qs(PublicMenuItem.objects.filter(id__in=sorted_ids).order_by("id"), True)
        return [_serialize_menu_item(item) for item in qs]

    def lock_inventory_products(self, product_ids: list[UUID]) -> list[dict[str, Any]]:
        if not product_ids:
            return []
        sorted_ids = sorted(product_ids, key=lambda x: str(x))
        qs = _lock_qs(PublicInvProduct.objects.filter(id__in=sorted_ids).order_by("id"), True)
        return [_serialize_inv_product(prod) for prod in qs]

    def get_slot_occupancy(
        self,
        *,
        canteen_id: UUID,
        target_date: date,
        now_utc: datetime,
    ) -> tuple[dict[str, int], int]:
        start_ist = datetime.combine(target_date, datetime.min.time(), tzinfo=IST)
        end_ist = datetime.combine(target_date, datetime.max.time(), tzinfo=IST)

        order_rows = (
            PublicOrder.objects.filter(
                canteen_id=canteen_id,
                created_at__gte=start_ist,
                created_at__lte=end_ist,
            )
            .exclude(status__in=("CANCELLED", "REJECTED"))
            .values("pickup_time")
            .annotate(total=Count("id"))
        )
        slot_counts: dict[str, int] = {
            row["pickup_time"]: int(row["total"]) for row in order_rows
        }
        concurrent_active = PublicOrder.objects.filter(
            canteen_id=canteen_id,
            status__in=ACTIVE_ORDER_STATUSES,
        ).count()

        active_holds = list(
            PaymentIntentModel.objects.filter(
                canteen_id=canteen_id,
                status__in=tuple(ACTIVE_HOLD_STATUSES),
                expires_at__gt=now_utc,
            )
        )
        for hold in active_holds:
            concurrent_active += 1
            snapshot = hold.cart_snapshot if isinstance(hold.cart_snapshot, dict) else {}
            hold_label = snapshot.get("slot_label")
            hold_date_raw = snapshot.get("target_date")
            if hold_label and hold_date_raw == target_date.isoformat():
                slot_counts[hold_label] = slot_counts.get(hold_label, 0) + 1
                continue
            slot_ist = hold.pickup_slot.astimezone(IST)
            if slot_ist.date() == target_date:
                label = hold_label or slot_ist.strftime("%H:%M")
                slot_counts[label] = slot_counts.get(label, 0) + 1

        return slot_counts, concurrent_active

    def reserve_inventory_stock(
        self,
        *,
        product_id: UUID,
        expected_min_stock: int,
        new_stock: int,
    ) -> bool:
        updated = PublicInvProduct.objects.filter(
            id=product_id,
            current_stock__gte=expected_min_stock,
        ).update(
            current_stock=F("current_stock") - expected_min_stock,
            updated_at=timezone.now(),
        )
        return updated > 0

    def sync_menu_sold_out_for_product(
        self,
        *,
        product_id: UUID,
        is_sold_out: bool,
    ) -> None:
        PublicMenuItem.objects.filter(inv_product_id=product_id).update(
            is_sold_out=is_sold_out,
            updated_at=timezone.now(),
        )

    def create_intent(
        self,
        *,
        intent_id: UUID,
        tenant_id: UUID,
        canteen_id: UUID,
        user_id: UUID,
        idempotency_key: str,
        request_hash: str,
        cart_snapshot: dict[str, Any],
        pickup_slot: datetime,
        subtotal_paise: int,
        gst_rate_percent: Decimal | str,
        gst_amount_paise: int,
        amount_paise: int,
        is_tax_inclusive: bool,
        currency: str,
        provider: str,
        provider_order_id: str,
        payment_session_id: str,
        upi_uri: str,
        payment_url: str,
        expires_at: datetime,
        created_at: datetime,
        status: str = PaymentStatus.CREATED.value,
    ) -> dict[str, Any]:
        obj = PaymentIntentModel.objects.create(
            id=intent_id,
            tenant_id=tenant_id,
            canteen_id=canteen_id,
            user_id=user_id,
            idempotency_key=str(UUID(str(idempotency_key))),
            request_hash=request_hash,
            cart_snapshot=cart_snapshot,
            pickup_slot=pickup_slot,
            subtotal_paise=subtotal_paise,
            gst_rate_percent=Decimal(str(gst_rate_percent)).quantize(Decimal("0.01")),
            gst_amount_paise=gst_amount_paise,
            amount_paise=amount_paise,
            is_tax_inclusive=is_tax_inclusive,
            currency=currency,
            provider=provider,
            provider_order_id=provider_order_id,
            payment_session_id=payment_session_id,
            upi_uri=upi_uri,
            payment_url=payment_url,
            status=status,
            order_id=None,
            expires_at=expires_at,
            created_at=created_at,
        )
        return _serialize_intent(obj)

    def mark_session_pending(
        self,
        *,
        intent_id: UUID,
        provider_order_id: str,
        payment_session_id: str,
        upi_uri: str,
        payment_url: str,
    ) -> dict[str, Any]:
        with transaction.atomic():
            obj = _lock_qs(
                PaymentIntentModel.objects.filter(id=intent_id),
                True,
            ).first()
            if obj is None:
                raise LookupError(f"PaymentIntent '{intent_id}' not found.")
            next_status = validate_payment_status_transition(
                obj.status,
                PaymentStatus.PENDING,
            )
            obj.provider_order_id = provider_order_id
            obj.payment_session_id = payment_session_id
            obj.upi_uri = upi_uri
            obj.payment_url = payment_url
            obj.status = next_status.value
            obj.save(
                update_fields=[
                    "provider_order_id",
                    "payment_session_id",
                    "upi_uri",
                    "payment_url",
                    "status",
                ]
            )
            return _serialize_intent(obj)

    def expire_intent_and_release_stock(
        self,
        *,
        intent_id: UUID,
        now_utc: datetime,
        target_status: str = PaymentStatus.EXPIRED.value,
    ) -> dict[str, Any] | None:
        with transaction.atomic():
            obj = _lock_qs(
                PaymentIntentModel.objects.filter(id=intent_id),
                True,
            ).first()
            if obj is None:
                return None
            if obj.status != PaymentStatus.PENDING.value:
                return _serialize_intent(obj)
            next_status = validate_payment_status_transition(obj.status, target_status)

            snapshot = obj.cart_snapshot
            raw_items = (
                snapshot.get("items", [])
                if isinstance(snapshot, dict)
                else (snapshot if isinstance(snapshot, list) else [])
            )

            restore_by_product: dict[UUID, int] = {}
            missing_product_menu_ids: list[UUID] = []
            qty_by_menu_id: dict[UUID, int] = {}

            for entry in raw_items:
                if not isinstance(entry, dict):
                    continue
                qty = int(entry.get("quantity") or 0)
                if qty <= 0:
                    continue
                inv_pid_raw = entry.get("inv_product_id")
                if inv_pid_raw:
                    pid = UUID(str(inv_pid_raw))
                    restore_by_product[pid] = restore_by_product.get(pid, 0) + qty
                elif entry.get("menu_item_id"):
                    mid = UUID(str(entry["menu_item_id"]))
                    missing_product_menu_ids.append(mid)
                    qty_by_menu_id[mid] = qty_by_menu_id.get(mid, 0) + qty

            if missing_product_menu_ids:
                for m in PublicMenuItem.objects.filter(id__in=missing_product_menu_ids):
                    if m.inv_product_id is not None:
                        qty = qty_by_menu_id.get(m.id, 0)
                        if qty > 0:
                            restore_by_product[m.inv_product_id] = (
                                restore_by_product.get(m.inv_product_id, 0) + qty
                            )

            if restore_by_product:
                sorted_pids = sorted(restore_by_product.keys(), key=lambda x: str(x))
                locked_products = list(
                    _lock_qs(
                        PublicInvProduct.objects.filter(id__in=sorted_pids).order_by("id"),
                        True,
                    )
                )
                for prod in locked_products:
                    qty_restore = restore_by_product.get(prod.id, 0)
                    if qty_restore <= 0:
                        continue
                    PublicInvProduct.objects.filter(id=prod.id).update(
                        current_stock=F("current_stock") + qty_restore,
                        updated_at=now_utc,
                    )
                    refreshed = PublicInvProduct.objects.get(id=prod.id)
                    if int(refreshed.current_stock or 0) > 0:
                        PublicMenuItem.objects.filter(
                            inv_product_id=prod.id,
                            is_sold_out=True,
                        ).update(is_sold_out=False, updated_at=now_utc)

            obj.status = next_status.value
            obj.save(update_fields=["status"])
            return _serialize_intent(obj)

    def update_intent_reconciliation(
        self,
        *,
        intent_id: UUID,
        status: str,
        order_id: UUID | None = None,
        transaction_reference_number: str | None = None,
    ) -> dict[str, Any] | None:
        with transaction.atomic():
            obj = _lock_qs(
                PaymentIntentModel.objects.filter(id=intent_id),
                True,
            ).first()
            if obj is None:
                return None
            next_status = validate_payment_status_transition(obj.status, status)
            obj.status = next_status.value
            update_fields = ["status"]
            if order_id is not None and obj.order_id is None:
                obj.order_id = order_id
                update_fields.append("order_id")
            cleaned_tx_ref = (transaction_reference_number or "").strip()
            if cleaned_tx_ref and not obj.transaction_reference_number:
                obj.transaction_reference_number = cleaned_tx_ref
                update_fields.append("transaction_reference_number")
            obj.save(update_fields=update_fields)
            return _serialize_intent(obj)

    def record_refund_ledger_entry(
        self,
        *,
        intent: dict[str, Any],
        order_id: UUID | None,
        now_utc: datetime,
    ) -> None:
        """Idempotently sync order payment_status and order_ledger on refund confirmation."""
        resolved_order_id = order_id or intent.get("order_id")
        if resolved_order_id is None:
            return
        with transaction.atomic():
            PublicOrder.objects.filter(id=resolved_order_id).update(
                payment_status=PaymentStatus.REFUNDED.value
            )
            if "order_ledger" not in connection.introspection.table_names():
                return
            db_order_id = (
                resolved_order_id.hex
                if connection.vendor == "sqlite"
                else str(resolved_order_id)
            )
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT id, payment_status FROM order_ledger WHERE order_id = %s",
                    [db_order_id],
                )
                existing = cursor.fetchone()
                if existing is not None:
                    if str(existing[1]).upper() == PaymentStatus.REFUNDED.value:
                        return
                    cursor.execute(
                        "UPDATE order_ledger SET payment_status = %s, updated_at = %s WHERE id = %s",
                        [PaymentStatus.REFUNDED.value, now_utc, existing[0]],
                    )
                    return

                import uuid as _uuid

                ledger_id = _uuid.uuid4()
                db_ledger_id = (
                    ledger_id.hex if connection.vendor == "sqlite" else str(ledger_id)
                )
                db_tenant_id = (
                    intent["tenant_id"].hex
                    if connection.vendor == "sqlite"
                    else str(intent["tenant_id"])
                )
                db_user_id = (
                    intent["user_id"].hex
                    if connection.vendor == "sqlite"
                    else str(intent["user_id"])
                )
                db_canteen_id = (
                    intent["canteen_id"].hex
                    if connection.vendor == "sqlite"
                    else str(intent["canteen_id"])
                )
                subtotal_dec = Decimal(int(intent.get("subtotal_paise") or 0)) / Decimal("100")
                gross_dec = Decimal(int(intent.get("amount_paise") or 0)) / Decimal("100")
                cursor.execute(
                    """
                    INSERT INTO order_ledger (
                        id, tenant_id, order_id, student_id, canteen_id,
                        payment_status, food_subtotal, commission_fee, target_net,
                        gross_payable, gateway_fee, gw_deduction, net_settled,
                        canteen_payable, platform_net, created_at, updated_at
                    ) VALUES (
                        %s, %s, %s, %s, %s,
                        %s, %s, %s, %s,
                        %s, %s, %s, %s,
                        %s, %s, %s, %s
                    )
                    """,
                    [
                        db_ledger_id,
                        db_tenant_id,
                        db_order_id,
                        db_user_id,
                        db_canteen_id,
                        PaymentStatus.REFUNDED.value,
                        str(subtotal_dec),
                        "0.00",
                        "0.00",
                        str(gross_dec),
                        "0.00",
                        "0.00",
                        str(gross_dec),
                        "0.00",
                        "0.00",
                        now_utc,
                        now_utc,
                    ],
                )

    def record_webhook_event_if_new(
        self,
        *,
        provider: str,
        provider_event_id: str,
        provider_order_id: str,
        event_type: str,
        raw_payload: dict[str, Any],
        signature_valid: bool,
        processed_at: datetime | None = None,
    ) -> bool:
        with transaction.atomic():
            existing = PaymentWebhookEventModel.objects.select_for_update().filter(
                provider=provider,
                provider_event_id=provider_event_id,
            ).first()
            if existing is not None:
                return False
            try:
                with transaction.atomic():
                    PaymentWebhookEventModel.objects.create(
                        provider=provider,
                        provider_event_id=provider_event_id,
                        provider_order_id=provider_order_id,
                        event_type=event_type,
                        raw_payload=raw_payload,
                        signature_valid=signature_valid,
                        processed_at=processed_at,
                    )
                    return True
            except IntegrityError:
                PaymentWebhookEventModel.objects.select_for_update().get(
                    provider=provider,
                    provider_event_id=provider_event_id,
                )
                return False

    def mark_webhook_event_processed(
        self,
        *,
        provider: str,
        provider_event_id: str,
        processed_at: datetime,
    ) -> None:
        PaymentWebhookEventModel.objects.filter(
            provider=provider,
            provider_event_id=provider_event_id,
        ).update(processed_at=processed_at)


DjangoPaymentWebhookEventRepository = DjangoPaymentIntentRepository
