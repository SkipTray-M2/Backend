"""Use case for tagging or clearing daily specials on live menu items."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID

from application.common.uow import UnitOfWork
from domain.common.exceptions import DomainException


class QuickMenuError(DomainException):
    """Base domain exception for Live Kitchen Menu Controls."""

    def __init__(self, code: str, message: str, http_status: int = 400) -> None:
        super().__init__(message, code=code, http_status=http_status)


class MenuItemNotFoundError(QuickMenuError):
    def __init__(self, item_id: UUID) -> None:
        super().__init__(
            code="MENU_ITEM_NOT_FOUND",
            message=f"Menu item {item_id} was not found.",
            http_status=404,
        )


class CrossCanteenAccessError(QuickMenuError):
    def __init__(self) -> None:
        super().__init__(
            code="FORBIDDEN_CANTEEN_ACCESS",
            message="You do not have permission to modify items for this canteen.",
            http_status=403,
        )


class InvalidSpecialConfigError(QuickMenuError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(code=code, message=message, http_status=400)


@dataclass(frozen=True)
class ActorContext:
    user_id: UUID
    tenant_id: UUID
    canteen_id: UUID | None
    role: str


@dataclass(frozen=True)
class MenuItemSnapshot:
    id: UUID
    tenant_id: UUID
    canteen_id: UUID
    name: str
    is_special: bool
    special_tag: str | None
    special_expires_at: datetime | None
    is_sold_out: bool


class MenuItemQuickMenuRepository(Protocol):
    """Port for reading and updating live menu item flags in public.menu_items."""

    def get_for_update(self, item_id: UUID) -> MenuItemSnapshot | None:
        """Fetch and row-lock a menu item by ID."""

    def update_special(
        self,
        item_id: UUID,
        *,
        is_special: bool,
        special_tag: str | None,
        special_expires_at: datetime | None,
        updated_at: datetime,
    ) -> MenuItemSnapshot:
        """Persist special fields on public.menu_items."""

    def update_sold_out(
        self,
        item_id: UUID,
        *,
        is_sold_out: bool,
        updated_at: datetime,
    ) -> MenuItemSnapshot:
        """Persist is_sold_out on public.menu_items without touching inv_products."""


@dataclass(frozen=True)
class TagItemAsSpecialCommand:
    item_id: UUID
    actor: ActorContext
    is_special: bool
    special_tag: str | None = None
    special_expires_at: datetime | None = None


@dataclass(frozen=True)
class TagItemAsSpecialResult:
    id: UUID
    canteen_id: UUID
    is_special: bool
    special_tag: str | None
    special_expires_at: datetime | None


def ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def assert_canteen_ownership(item: MenuItemSnapshot, actor: ActorContext) -> None:
    if (
        actor.canteen_id is None
        or item.tenant_id != actor.tenant_id
        or item.canteen_id != actor.canteen_id
    ):
        raise CrossCanteenAccessError()


class TagItemAsSpecial:
    """Mark or unmark a menu item as a daily special with future expiry validation."""

    MAX_TAG_LENGTH = 32

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        menu_repo: MenuItemQuickMenuRepository,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._menu_repo = menu_repo
        self._clock = clock or (lambda: datetime.now(UTC))

    def execute(self, cmd: TagItemAsSpecialCommand) -> TagItemAsSpecialResult:
        now_utc = ensure_utc(self._clock())

        if cmd.is_special:
            normalized_tag = (cmd.special_tag or "").strip()
            if not normalized_tag:
                raise InvalidSpecialConfigError(
                    "INVALID_SPECIAL_TAG",
                    "special_tag is required when is_special is true.",
                )
            if len(normalized_tag) > self.MAX_TAG_LENGTH:
                raise InvalidSpecialConfigError(
                    "SPECIAL_TAG_TOO_LONG",
                    f"special_tag must be at most {self.MAX_TAG_LENGTH} characters.",
                )
            if cmd.special_expires_at is None:
                raise InvalidSpecialConfigError(
                    "MISSING_SPECIAL_EXPIRY",
                    "special_expires_at is required when is_special is true.",
                )
            expires_at_utc = ensure_utc(cmd.special_expires_at)
            if expires_at_utc <= now_utc:
                raise InvalidSpecialConfigError(
                    "INVALID_SPECIAL_EXPIRY",
                    "special_expires_at must be in the future.",
                )
        else:
            normalized_tag = None
            expires_at_utc = None

        with self._uow_factory():
            item = self._menu_repo.get_for_update(cmd.item_id)
            if item is None:
                raise MenuItemNotFoundError(cmd.item_id)

            assert_canteen_ownership(item, cmd.actor)

            updated = self._menu_repo.update_special(
                item.id,
                is_special=cmd.is_special,
                special_tag=normalized_tag,
                special_expires_at=expires_at_utc,
                updated_at=now_utc,
            )

        return TagItemAsSpecialResult(
            id=updated.id,
            canteen_id=updated.canteen_id,
            is_special=updated.is_special,
            special_tag=updated.special_tag,
            special_expires_at=updated.special_expires_at,
        )
