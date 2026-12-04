"""Use case for instant sold-out toggle without mutating inventory stock."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from application.canteens.tag_special import (
    ActorContext,
    MenuItemNotFoundError,
    MenuItemQuickMenuRepository,
    assert_canteen_ownership,
    ensure_utc,
)
from application.common.uow import UnitOfWork


@dataclass(frozen=True)
class ToggleItemSoldOutCommand:
    item_id: UUID
    actor: ActorContext
    is_sold_out: bool | None = None


@dataclass(frozen=True)
class ToggleItemSoldOutResult:
    id: UUID
    canteen_id: UUID
    is_sold_out: bool


class ToggleItemSoldOut:
    """
    Immediately toggle (or explicitly set) menu_items.is_sold_out
    without mutating inv_products.current_stock.
    """

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        menu_repo: MenuItemQuickMenuRepository,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._menu_repo = menu_repo
        self._clock = clock or (lambda: datetime.now(UTC))

    def execute(self, cmd: ToggleItemSoldOutCommand) -> ToggleItemSoldOutResult:
        now_utc = ensure_utc(self._clock())

        with self._uow_factory():
            item = self._menu_repo.get_for_update(cmd.item_id)
            if item is None:
                raise MenuItemNotFoundError(cmd.item_id)

            assert_canteen_ownership(item, cmd.actor)

            target_state = (
                cmd.is_sold_out if cmd.is_sold_out is not None else not item.is_sold_out
            )
            updated = self._menu_repo.update_sold_out(
                item.id,
                is_sold_out=target_state,
                updated_at=now_utc,
            )

        return ToggleItemSoldOutResult(
            id=updated.id,
            canteen_id=updated.canteen_id,
            is_sold_out=updated.is_sold_out,
        )
