"""Consumer order use cases: PlaceOrder, Reorder, Cancel, Active, RequestOTP (PRD 1B)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Callable
from uuid import NAMESPACE_URL, UUID, uuid5

from application.canteens.consumer_use_cases import (
    config_entity_from_row,
    enforce_canteen_max_order_items,
    verify_canteen_in_tenant,
)
from application.common.uow import UnitOfWork
from application.ports import (
    AccountRepository,
    AuditLogRepository,
    CanteenRepository,
    FavoriteRepository,
    InventoryRepository,
    MenuRepository,
    NotificationRepository,
    OrderRepository,
    PushNotificationGateway,
)
from domain.accounts.policies import StrikePolicy
from domain.canteens.entities import apply_stock_movement, resolve_effective_special
from domain.canteens.scheduling import (
    IST,
    calculate_order_schedule,
    compute_prep_minutes,
    find_next_feasible_slot,
)
from domain.common.exceptions import (
    ForbiddenDomainException,
    InvalidOrderTransitionException,
    ItemSoldOutException,
    NotFoundDomainException,
    ValidationDomainException,
)
from domain.orders.otp import (
    OTP_MAX_ATTEMPTS,
    create_otp_challenge,
    ensure_otp_request_allowed,
)
from domain.orders.state_machine import ensure_consumer_can_cancel


@dataclass(frozen=True)
class OrderItemInput:
    menu_item_id: UUID
    quantity: int


@dataclass(frozen=True)
class PlaceOrderCommand:
    tenant_id: UUID
    user_id: UUID
    canteen_id: UUID
    pickup_time: str
    requested_pickup_time: str
    is_takeaway: bool
    idempotency_key: str
    items: list[OrderItemInput]
    now_ist: datetime | None = None


def _quantize_2dp(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _normalize_idempotency_uuid(raw_key: str) -> str:
    cleaned = raw_key.strip()
    try:
        return str(UUID(cleaned))
    except ValueError:
        return str(uuid5(NAMESPACE_URL, cleaned))


class PlaceOrderUseCase:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        account_repo: AccountRepository,
        canteen_repo: CanteenRepository,
        menu_repo: MenuRepository,
        inventory_repo: InventoryRepository,
        order_repo: OrderRepository,
        notification_repo: NotificationRepository,
        push_gateway: PushNotificationGateway,
    ) -> None:
        self._uow_factory = uow_factory
        self._account_repo = account_repo
        self._canteen_repo = canteen_repo
        self._menu_repo = menu_repo
        self._inventory_repo = inventory_repo
        self._order_repo = order_repo
        self._notification_repo = notification_repo
        self._push_gateway = push_gateway

    def execute(self, cmd: PlaceOrderCommand) -> dict[str, Any]:
        if not cmd.items:
            raise ValidationDomainException("Order must contain at least one item.", code="EMPTY_ORDER")
        if not cmd.idempotency_key or not cmd.idempotency_key.strip():
            raise ValidationDomainException("idempotency_key is required.", code="MISSING_IDEMPOTENCY_KEY")

        aggregated_qty: dict[UUID, int] = {}
        for entry in cmd.items:
            if (
                isinstance(entry.quantity, bool)
                or not isinstance(entry.quantity, int)
                or entry.quantity <= 0
            ):
                raise ValidationDomainException("Item quantity must be >= 1.", code="INVALID_QUANTITY")
            aggregated_qty[entry.menu_item_id] = aggregated_qty.get(entry.menu_item_id, 0) + entry.quantity

        sorted_item_ids = sorted(aggregated_qty.keys(), key=lambda x: str(x))
        idem_uuid = _normalize_idempotency_uuid(cmd.idempotency_key)
        now_ist = cmd.now_ist or datetime.now(IST)
        now_utc = now_ist.astimezone(timezone.utc)

        with self._uow_factory():
            existing = self._order_repo.get_by_idempotency_key(
                tenant_id=cmd.tenant_id,
                user_id=cmd.user_id,
                idempotency_key=idem_uuid,
            )
            if existing is not None:
                return existing

            profile = self._account_repo.get_profile(cmd.user_id, for_update=True)
            if profile is None:
                raise NotFoundDomainException("Consumer profile not found.", code="PROFILE_NOT_FOUND")
            StrikePolicy.ensure_not_suspended(
                strike_count=int(profile.get("strike_count", 0)),
                suspended_until=profile.get("suspended_until"),
                now_utc=now_utc,
            )

            canteen = verify_canteen_in_tenant(
                self._canteen_repo,
                canteen_id=cmd.canteen_id,
                tenant_id=cmd.tenant_id,
            )
            if not canteen["is_active"]:
                raise ValidationDomainException("Canteen is currently inactive.", code="CANTEEN_INACTIVE")

            config_row = self._canteen_repo.get_lunch_slot_config(cmd.canteen_id, for_update=True)
            config = config_entity_from_row(config_row)
            enforce_canteen_max_order_items(
                (entry.quantity for entry in cmd.items),
                config_row=config_row,
            )

            locked_items = self._menu_repo.get_menu_items_by_ids(sorted_item_ids, for_update=True)
            items_by_id = {item["id"]: item for item in locked_items}
            if len(items_by_id) != len(sorted_item_ids):
                raise NotFoundDomainException("One or more menu items were not found.", code="MENU_ITEM_NOT_FOUND")

            prep_times: list[int] = []
            inv_qty_by_product: dict[UUID, int] = {}
            for item_id in sorted_item_ids:
                item = items_by_id[item_id]
                if item["canteen_id"] != cmd.canteen_id:
                    raise ValidationDomainException(
                        "All order items must belong to the target canteen.",
                        code="CROSS_CANTEEN_ITEM",
                    )
                if not item.get("is_available", True) or item.get("is_sold_out", False):
                    raise ItemSoldOutException(item.get("name"))
                prep_times.append(int(item.get("prep_time_minutes", 10)))
                inv_pid = item.get("inv_product_id")
                if inv_pid is not None:
                    inv_qty_by_product[inv_pid] = inv_qty_by_product.get(inv_pid, 0) + aggregated_qty[item_id]

            sorted_product_ids = sorted(inv_qty_by_product.keys(), key=lambda x: str(x))
            locked_products = (
                self._inventory_repo.get_products_by_ids(sorted_product_ids, for_update=True)
                if sorted_product_ids
                else []
            )
            products_by_id = {p["id"]: p for p in locked_products}

            slot_counts = self._canteen_repo.get_slot_order_counts(cmd.canteen_id, now_ist.date())
            concurrent_active = self._canteen_repo.count_concurrent_active_orders(cmd.canteen_id)
            total_qty = sum(aggregated_qty.values())

            target_ready_utc, prep_minutes = calculate_order_schedule(
                config=config,
                requested_slot_label=cmd.pickup_time,
                target_date=now_ist.date(),
                now_ist=now_ist,
                item_prep_times=prep_times,
                total_quantity=total_qty,
                slot_order_counts=slot_counts,
                concurrent_active_count=concurrent_active,
            )

            for pid in sorted_product_ids:
                prod = products_by_id.get(pid)
                if prod is None:
                    raise NotFoundDomainException("Linked inventory product not found.", code="PRODUCT_NOT_FOUND")
                qty_needed = inv_qty_by_product[pid]
                _, new_stock = apply_stock_movement(
                    current_stock=int(prod["current_stock"]),
                    transaction_type="SALE",
                    quantity=qty_needed,
                )
                self._inventory_repo.update_product_stock(product_id=pid, new_stock=new_stock)
                self._inventory_repo.append_transaction(
                    tenant_id=cmd.tenant_id,
                    canteen_id=cmd.canteen_id,
                    product_id=pid,
                    transaction_type="SALE",
                    quantity=-qty_needed,
                    notes=f"Order deduction ({cmd.idempotency_key})",
                    created_by=cmd.user_id,
                )
                if new_stock == 0:
                    self._menu_repo.sync_sold_out_for_product(product_id=pid, is_sold_out=True)

            tax_config = self._canteen_repo.get_tax_config(cmd.canteen_id) or {}
            default_gst = Decimal(str(tax_config.get("gst_rate_percent", "0.00")))
            is_tax_inclusive = bool(tax_config.get("is_tax_inclusive", True))

            subtotal = Decimal("0.00")
            total_tax = Decimal("0.00")
            order_items_payload: list[dict[str, Any]] = []

            for item_id in sorted_item_ids:
                item = items_by_id[item_id]
                qty = aggregated_qty[item_id]
                unit_price = _quantize_2dp(Decimal(str(item["price"])))
                line_amount = _quantize_2dp(unit_price * qty)
                rate = (
                    Decimal(str(item["gst_rate_percent"]))
                    if item.get("gst_rate_percent") is not None
                    else default_gst
                )
                if rate > Decimal("0.00"):
                    if is_tax_inclusive:
                        base_amount = _quantize_2dp(line_amount / (Decimal("1") + rate / Decimal("100")))
                        line_tax = line_amount - base_amount
                        subtotal += base_amount
                    else:
                        line_tax = _quantize_2dp(line_amount * rate / Decimal("100"))
                        subtotal += line_amount
                    total_tax += line_tax
                else:
                    subtotal += line_amount

                order_items_payload.append(
                    {
                        "menu_item_id": item_id,
                        "item_name": item["name"],
                        "quantity": qty,
                        "unit_price": unit_price,
                    }
                )

            total_amount = _quantize_2dp(subtotal + total_tax)
            order_number = self._order_repo.next_daily_order_number(
                canteen_id=cmd.canteen_id,
                order_date=now_ist.date(),
            )
            created_order = self._order_repo.create_order_with_items(
                tenant_id=cmd.tenant_id,
                canteen_id=cmd.canteen_id,
                user_id=cmd.user_id,
                order_number=order_number,
                pickup_time=cmd.pickup_time,
                requested_pickup_time=cmd.requested_pickup_time or cmd.pickup_time,
                target_ready_by_time=target_ready_utc,
                prep_time_minutes=prep_minutes,
                is_takeaway=cmd.is_takeaway,
                idempotency_key=idem_uuid,
                subtotal_amount=subtotal,
                total_tax_amount=total_tax,
                total_amount=total_amount,
                items=order_items_payload,
            )

            self._notification_repo.create_notification(
                user_id=cmd.user_id,
                order_id=created_order["id"],
                order_number=order_number,
                status="PLACED",
                title=f"Order #{order_number} Placed",
                message=f"Your order for pickup at {cmd.pickup_time} has been placed.",
            )

        tokens = self._notification_repo.list_user_device_tokens(user_id=cmd.user_id)
        if tokens:
            try:
                self._push_gateway.send_push(
                    tokens=tokens,
                    title=f"Order #{order_number} Placed",
                    body=f"Pickup slot: {cmd.pickup_time}",
                    data={"order_id": str(created_order["id"])},
                )
            except Exception:
                pass

        return created_order


def _resolve_reorder_source(
    *,
    order_repo: OrderRepository,
    favorite_repo: FavoriteRepository,
    user_id: UUID,
    tenant_id: UUID,
    source_type: str,
    source_id: UUID,
) -> tuple[UUID, list[dict[str, Any]]]:
    kind = (source_type or "").strip().upper()
    if kind == "ORDER":
        order = order_repo.get_order_by_id(source_id)
        if order is None or order["tenant_id"] != tenant_id:
            raise NotFoundDomainException("Source order not found.", code="ORDER_NOT_FOUND")
        if order["user_id"] != user_id:
            raise ForbiddenDomainException("Cannot reorder another user's order.")
        if order["status"] != "COLLECTED":
            raise ValidationDomainException(
                "Only COLLECTED orders can be reordered.",
                code="ORDER_NOT_COLLECTED",
            )
        return order["canteen_id"], [
            {
                "menu_item_id": it["menu_item_id"],
                "quantity": int(it["quantity"]),
                "previous_unit_price": Decimal(str(it["unit_price"])),
            }
            for it in order.get("items", [])
        ]

    if kind == "PRESET":
        fav = favorite_repo.get_favorite_by_id(favorite_id=source_id, user_id=user_id)
        if fav is None or fav["tenant_id"] != tenant_id or fav["favorite_type"] != "PRESET":
            raise NotFoundDomainException("Preset favorite not found.", code="PRESET_NOT_FOUND")
        return fav["canteen_id"], [
            {
                "menu_item_id": UUID(str(it["menu_item_id"])),
                "quantity": int(it.get("quantity", 1)),
                "previous_unit_price": None,
            }
            for it in (fav.get("preset_items") or [])
        ]

    raise ValidationDomainException("source_type must be ORDER or PRESET.", code="INVALID_SOURCE_TYPE")


class OneTapReorderPreviewUseCase:
    def __init__(
        self,
        order_repo: OrderRepository,
        favorite_repo: FavoriteRepository,
        menu_repo: MenuRepository,
        canteen_repo: CanteenRepository,
    ) -> None:
        self._order_repo = order_repo
        self._favorite_repo = favorite_repo
        self._menu_repo = menu_repo
        self._canteen_repo = canteen_repo

    def execute(
        self,
        *,
        tenant_id: UUID,
        user_id: UUID,
        source_type: str,
        source_id: UUID,
        now_ist: datetime | None = None,
    ) -> dict[str, Any]:
        canteen_id, src_items = _resolve_reorder_source(
            order_repo=self._order_repo,
            favorite_repo=self._favorite_repo,
            user_id=user_id,
            tenant_id=tenant_id,
            source_type=source_type,
            source_id=source_id,
        )
        item_ids = [it["menu_item_id"] for it in src_items]
        current_items = {m["id"]: m for m in self._menu_repo.get_menu_items_by_ids(item_ids)}

        current_ist = now_ist or datetime.now(IST)
        now_utc = current_ist.astimezone(timezone.utc)
        preview_items: list[dict[str, Any]] = []
        available_prep_times: list[int] = []
        available_qty = 0

        for src in src_items:
            mid = src["menu_item_id"]
            cur = current_items.get(mid)
            is_sold_out = cur is None or not cur.get("is_available", True) or bool(cur.get("is_sold_out", False))
            cur_price = _quantize_2dp(Decimal(str(cur["price"]))) if cur else None
            prev_price = src["previous_unit_price"]
            price_changed = prev_price is not None and cur_price is not None and cur_price != prev_price
            eff_special, eff_tag = (
                resolve_effective_special(
                    is_special=bool(cur.get("is_special", False)),
                    special_tag=cur.get("special_tag"),
                    special_expires_at=cur.get("special_expires_at"),
                    now_utc=now_utc,
                )
                if cur is not None
                else (False, None)
            )

            if not is_sold_out and cur is not None:
                available_prep_times.append(int(cur.get("prep_time_minutes", 10)))
                available_qty += src["quantity"]

            preview_items.append(
                {
                    "menu_item_id": mid,
                    "name": cur["name"] if cur else None,
                    "quantity": src["quantity"],
                    "is_sold_out": is_sold_out,
                    "is_special": eff_special,
                    "special_tag": eff_tag,
                    "previous_unit_price": str(prev_price) if prev_price is not None else None,
                    "current_unit_price": str(cur_price) if cur_price is not None else None,
                    "price_changed": price_changed,
                }
            )

        config = config_entity_from_row(self._canteen_repo.get_lunch_slot_config(canteen_id))
        prep_minutes = compute_prep_minutes(available_prep_times, available_qty)
        next_slot = find_next_feasible_slot(
            config=config,
            target_date=current_ist.date(),
            now_ist=current_ist,
            prep_minutes=prep_minutes,
            slot_order_counts=self._canteen_repo.get_slot_order_counts(canteen_id, current_ist.date()),
            concurrent_active_count=self._canteen_repo.count_concurrent_active_orders(canteen_id),
        )

        return {
            "canteen_id": canteen_id,
            "items": preview_items,
            "next_feasible_slot": next_slot,
            "can_reorder": available_qty > 0 and next_slot is not None,
        }


class OneTapReorderUseCase:
    def __init__(
        self,
        order_repo: OrderRepository,
        favorite_repo: FavoriteRepository,
        menu_repo: MenuRepository,
        canteen_repo: CanteenRepository,
        place_order_uc: PlaceOrderUseCase,
    ) -> None:
        self._order_repo = order_repo
        self._favorite_repo = favorite_repo
        self._menu_repo = menu_repo
        self._canteen_repo = canteen_repo
        self._place_order_uc = place_order_uc

    def execute(
        self,
        *,
        tenant_id: UUID,
        user_id: UUID,
        source_type: str,
        source_id: UUID,
        pickup_time: str | None,
        is_takeaway: bool,
        exclude_item_ids: list[UUID] | None,
        idempotency_key: str,
        now_ist: datetime | None = None,
    ) -> dict[str, Any]:
        canteen_id, src_items = _resolve_reorder_source(
            order_repo=self._order_repo,
            favorite_repo=self._favorite_repo,
            user_id=user_id,
            tenant_id=tenant_id,
            source_type=source_type,
            source_id=source_id,
        )
        excluded = set(exclude_item_ids or [])
        filtered = [it for it in src_items if it["menu_item_id"] not in excluded]
        if not filtered:
            raise ValidationDomainException("No items remain after exclusions.", code="EMPTY_ORDER")

        current_ist = now_ist or datetime.now(IST)
        current_utc = current_ist.astimezone(timezone.utc)
        item_rows = self._menu_repo.get_menu_items_by_ids([it["menu_item_id"] for it in filtered])
        for row in item_rows:
            eff_special, eff_tag = resolve_effective_special(
                is_special=bool(row.get("is_special", False)),
                special_tag=row.get("special_tag"),
                special_expires_at=row.get("special_expires_at"),
                now_utc=current_utc,
            )
            row["is_special"] = eff_special
            row["special_tag"] = eff_tag

        chosen_slot = pickup_time
        if not chosen_slot:
            prep_times = [int(r.get("prep_time_minutes", 10)) for r in item_rows]
            total_qty = sum(it["quantity"] for it in filtered)
            config = config_entity_from_row(self._canteen_repo.get_lunch_slot_config(canteen_id))
            chosen_slot = find_next_feasible_slot(
                config=config,
                target_date=current_ist.date(),
                now_ist=current_ist,
                prep_minutes=compute_prep_minutes(prep_times, total_qty),
                slot_order_counts=self._canteen_repo.get_slot_order_counts(canteen_id, current_ist.date()),
                concurrent_active_count=self._canteen_repo.count_concurrent_active_orders(canteen_id),
            )
            if not chosen_slot:
                raise ValidationDomainException(
                    "No feasible pickup slot is available for reorder today.",
                    code="NO_FEASIBLE_SLOT",
                )

        return self._place_order_uc.execute(
            PlaceOrderCommand(
                tenant_id=tenant_id,
                user_id=user_id,
                canteen_id=canteen_id,
                pickup_time=chosen_slot,
                requested_pickup_time=chosen_slot,
                is_takeaway=is_takeaway,
                idempotency_key=idempotency_key,
                items=[OrderItemInput(menu_item_id=it["menu_item_id"], quantity=it["quantity"]) for it in filtered],
                now_ist=current_ist,
            )
        )


class ListActiveOrdersUseCase:
    def __init__(self, order_repo: OrderRepository) -> None:
        self._order_repo = order_repo

    def execute(self, *, tenant_id: UUID, user_id: UUID) -> list[dict[str, Any]]:
        return self._order_repo.list_active_orders_for_user(tenant_id=tenant_id, user_id=user_id)


class ListOrderHistoryUseCase:
    def __init__(self, order_repo: OrderRepository) -> None:
        self._order_repo = order_repo

    def execute(self, *, tenant_id: UUID, user_id: UUID) -> list[dict[str, Any]]:
        return self._order_repo.list_order_history_for_user(tenant_id=tenant_id, user_id=user_id)


class CancelOrderUseCase:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        order_repo: OrderRepository,
        menu_repo: MenuRepository,
        inventory_repo: InventoryRepository,
        refund_use_case: Any | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._order_repo = order_repo
        self._menu_repo = menu_repo
        self._inventory_repo = inventory_repo
        self._refund_use_case = refund_use_case

    def execute(
        self,
        *,
        tenant_id: UUID,
        user_id: UUID,
        order_id: UUID,
        cancellation_reason: str | None = None,
    ) -> dict[str, Any]:
        refund_intent: dict[str, Any] | None = None
        cleaned_reason = (cancellation_reason or "").strip() or None
        with self._uow_factory():
            order = self._order_repo.get_order_by_id(order_id, for_update=True)
            if order is None or order["tenant_id"] != tenant_id:
                raise NotFoundDomainException("Order not found.", code="ORDER_NOT_FOUND")
            if order["user_id"] != user_id:
                raise ForbiddenDomainException("You can only cancel your own orders.")

            ensure_consumer_can_cancel(order["status"])

            item_ids = sorted({it["menu_item_id"] for it in order.get("items", [])}, key=lambda x: str(x))
            menu_items = {m["id"]: m for m in self._menu_repo.get_menu_items_by_ids(item_ids, for_update=True)}
            restore_by_product: dict[UUID, int] = {}
            for it in order.get("items", []):
                m = menu_items.get(it["menu_item_id"])
                if m and m.get("inv_product_id") is not None:
                    pid = m["inv_product_id"]
                    restore_by_product[pid] = restore_by_product.get(pid, 0) + int(it["quantity"])

            if restore_by_product:
                sorted_pids = sorted(restore_by_product.keys(), key=lambda x: str(x))
                products = {
                    p["id"]: p
                    for p in self._inventory_repo.get_products_by_ids(sorted_pids, for_update=True)
                }
                for pid in sorted_pids:
                    prod = products.get(pid)
                    if prod is None:
                        continue
                    qty_restore = restore_by_product[pid]
                    _, new_stock = apply_stock_movement(
                        current_stock=int(prod["current_stock"]),
                        transaction_type="STOCK_IN",
                        quantity=qty_restore,
                    )
                    self._inventory_repo.update_product_stock(product_id=pid, new_stock=new_stock)
                    self._inventory_repo.append_transaction(
                        tenant_id=tenant_id,
                        canteen_id=order["canteen_id"],
                        product_id=pid,
                        transaction_type="ADJUSTMENT",
                        quantity=qty_restore,
                        notes=f"Restored on order {order_id} cancellation",
                        created_by=user_id,
                    )
                    if new_stock > 0:
                        self._menu_repo.sync_sold_out_for_product(product_id=pid, is_sold_out=False)

            updated_order = self._order_repo.update_order_status(
                order_id=order_id,
                status="CANCELLED",
                cancellation_reason=cleaned_reason,
            )
            if self._refund_use_case is not None:
                refund_intent = self._refund_use_case.mark_refund_required_for_order(
                    order=order,
                )

        if refund_intent is not None and self._refund_use_case is not None:
            self._refund_use_case.initiate_and_reconcile_refund(
                intent_id=refund_intent["id"],
                order_id=order_id,
                reason=cleaned_reason or "order_cancelled",
            )
        return updated_order


class RequestCollectionOTPUseCase:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        order_repo: OrderRepository,
        audit_repo: AuditLogRepository,
        otp_secret: str,
    ) -> None:
        self._uow_factory = uow_factory
        self._order_repo = order_repo
        self._audit_repo = audit_repo
        self._otp_secret = otp_secret

    def execute(
        self,
        *,
        tenant_id: UUID,
        user_id: UUID,
        order_id: UUID,
        ip_address: str | None = None,
        now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        current_utc = now_utc or datetime.now(timezone.utc)
        with self._uow_factory():
            order = self._order_repo.get_order_by_id(order_id, for_update=True)
            if order is None or order["tenant_id"] != tenant_id:
                raise NotFoundDomainException("Order not found.", code="ORDER_NOT_FOUND")
            if order["user_id"] != user_id:
                raise ForbiddenDomainException("You can only request OTP for your own orders.")
            if order["status"] != "READY":
                raise InvalidOrderTransitionException(order["status"], "OTP_CHALLENGE (requires READY)")

            existing = self._order_repo.get_otp_challenge(order_id, for_update=True)
            if existing is not None:
                ensure_otp_request_allowed(
                    attempts=int(existing.get("attempts", 0)),
                    max_attempts=int(existing.get("max_attempts", OTP_MAX_ATTEMPTS)),
                    resend_available_at=existing.get("resend_available_at"),
                    now_utc=current_utc,
                    status=existing.get("status"),
                )

            challenge = create_otp_challenge(
                secret_key=self._otp_secret,
                order_id=order_id,
                now_utc=current_utc,
            )
            self._order_repo.upsert_otp_challenge(
                tenant_id=tenant_id,
                canteen_id=order["canteen_id"],
                user_id=user_id,
                order_id=order_id,
                otp_hash=challenge.otp_hash,
                expires_at=challenge.expires_at,
                resend_available_at=challenge.resend_available_at,
                max_attempts=OTP_MAX_ATTEMPTS,
            )
            self._audit_repo.record_security_event(
                tenant_id=tenant_id,
                canteen_id=order["canteen_id"],
                order_id=order_id,
                actor_id=user_id,
                action_type="OTP_GENERATED",
                attempt_count=int(existing.get("attempts", 0)) if existing else 0,
                ip_address=ip_address,
                metadata={"expires_at": challenge.expires_at.isoformat()},
            )

        return {
            "order_id": order_id,
            "otp_code": challenge.otp_code,
            "qr_payload": challenge.qr_payload,
            "expires_at": challenge.expires_at,
            "resend_available_at": challenge.resend_available_at,
        }
