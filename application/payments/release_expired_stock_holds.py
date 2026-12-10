"""Scheduled Expired Stock Hold Sweeper use case (Unit 9, PRD 6B-07)."""

from __future__ import annotations

from datetime import datetime, timezone
import logging
from typing import Any, Callable
from uuid import UUID

from application.common.uow import UnitOfWork
from application.ports import InventoryRepository, MenuRepository, PaymentIntentRepository
from domain.canteens.entities import apply_stock_movement

logger = logging.getLogger(__name__)


def _parse_uuid(raw_value: Any) -> UUID | None:
    if raw_value is None:
        return None
    if isinstance(raw_value, UUID):
        return raw_value
    try:
        return UUID(str(raw_value))
    except (TypeError, ValueError):
        return None


class ReleaseExpiredStockHoldsUseCase:
    """
    Identify expired unpaid payment intents (status == 'PENDING', order_id IS NULL,
    expires_at <= now_utc), lock them with select_for_update(skip_locked=True),
    transition them to EXPIRED, and release reserved inventory atomically.
    """

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        payment_intent_repo: PaymentIntentRepository,
        menu_repo: MenuRepository,
        inventory_repo: InventoryRepository,
    ) -> None:
        self._uow_factory = uow_factory
        self._payment_intent_repo = payment_intent_repo
        self._menu_repo = menu_repo
        self._inventory_repo = inventory_repo

    def _collect_release_quantities(self, snapshot: dict[str, Any]) -> dict[UUID, int]:
        if snapshot.get("stock_released") is True:
            return {}

        restore_by_product: dict[UUID, int] = {}
        menu_qty_by_item: dict[UUID, int] = {}

        entries: list[Any] | None = None
        for key in ("reservations", "reserved_items", "items"):
            candidate = snapshot.get(key)
            if isinstance(candidate, list) and candidate:
                entries = candidate
                break

        if not entries:
            return {}

        for entry in entries:
            if not isinstance(entry, dict):
                continue
            try:
                qty = int(entry.get("quantity", 0))
            except (TypeError, ValueError):
                continue
            if qty <= 0:
                continue
            pid = _parse_uuid(entry.get("inv_product_id") or entry.get("product_id"))
            if pid is not None:
                restore_by_product[pid] = restore_by_product.get(pid, 0) + qty
                continue
            mid = _parse_uuid(entry.get("menu_item_id"))
            if mid is not None:
                menu_qty_by_item[mid] = menu_qty_by_item.get(mid, 0) + qty

        if menu_qty_by_item:
            sorted_item_ids = sorted(menu_qty_by_item.keys(), key=lambda x: str(x))
            menu_items = {
                m["id"]: m
                for m in self._menu_repo.get_menu_items_by_ids(sorted_item_ids, for_update=False)
            }
            for mid in sorted_item_ids:
                menu_item = menu_items.get(mid)
                if menu_item and menu_item.get("inv_product_id") is not None:
                    pid = menu_item["inv_product_id"]
                    restore_by_product[pid] = restore_by_product.get(pid, 0) + menu_qty_by_item[mid]

        return restore_by_product

    def execute(
        self,
        *,
        now_utc: datetime | None = None,
        batch_size: int = 100,
    ) -> dict[str, Any]:
        effective_now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
        safe_batch = max(1, min(int(batch_size), 500))

        expired_ids: list[UUID] = []
        released_items_count = 0

        with self._uow_factory():
            intents = self._payment_intent_repo.lock_expired_unpaid_intents(
                now_utc=effective_now,
                limit=safe_batch,
            )

            for intent in intents:
                if intent.get("status") not in ("CREATED", "PENDING") or intent.get("order_id") is not None:
                    continue

                snapshot = dict(intent.get("cart_snapshot") or {})
                restore_by_product = self._collect_release_quantities(snapshot)

                if restore_by_product:
                    sorted_pids = sorted(restore_by_product.keys(), key=lambda x: str(x))
                    products = {
                        p["id"]: p
                        for p in self._inventory_repo.get_products_by_ids(sorted_pids, for_update=True)
                    }
                    for pid in sorted_pids:
                        product = products.get(pid)
                        if product is None:
                            continue
                        qty_restore = restore_by_product[pid]
                        _, new_stock = apply_stock_movement(
                            current_stock=int(product["current_stock"]),
                            transaction_type="STOCK_IN",
                            quantity=qty_restore,
                        )
                        self._inventory_repo.update_product_stock(product_id=pid, new_stock=new_stock)
                        self._inventory_repo.append_transaction(
                            tenant_id=intent["tenant_id"],
                            canteen_id=intent["canteen_id"],
                            product_id=pid,
                            transaction_type="ADJUSTMENT",
                            quantity=qty_restore,
                            notes=f"Released expired stock hold (intent {intent['id']})",
                            created_by=intent["user_id"],
                        )
                        if new_stock > 0:
                            self._menu_repo.sync_sold_out_for_product(product_id=pid, is_sold_out=False)
                        released_items_count += qty_restore

                snapshot["stock_released"] = True
                self._payment_intent_repo.mark_intent_expired(
                    intent_id=intent["id"],
                    cart_snapshot=snapshot,
                    updated_at=effective_now,
                )
                expired_ids.append(intent["id"])

        if expired_ids:
            logger.info(
                "Expired %d payment intent(s) and released %d reserved stock unit(s).",
                len(expired_ids),
                released_items_count,
            )

        return {
            "expired_count": len(expired_ids),
            "released_items_count": released_items_count,
            "expired_intent_ids": expired_ids,
        }
