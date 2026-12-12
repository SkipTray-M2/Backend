"""Use case for updating the authenticated user's own phone number."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from application.common.uow import UnitOfWork
from application.ports import AccountRepository
from domain.accounts.policies import validate_and_normalize_phone_number
from domain.common.exceptions import NotFoundDomainException


@dataclass(frozen=True)
class UpdateAccountPhoneNumberCommand:
    user_id: UUID
    phone_number: Any


class UpdateAccountPhoneNumberUseCase:
    """Validate and persist phone_number on the authenticated user's profile."""

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        account_repo: AccountRepository,
    ) -> None:
        self._uow_factory = uow_factory
        self._account_repo = account_repo

    def execute(self, cmd: UpdateAccountPhoneNumberCommand) -> dict[str, Any]:
        normalized_phone = validate_and_normalize_phone_number(cmd.phone_number)
        with self._uow_factory():
            profile = self._account_repo.get_profile(cmd.user_id, for_update=True)
            if profile is None:
                raise NotFoundDomainException(
                    "User profile not found.", code="PROFILE_NOT_FOUND"
                )
            return self._account_repo.update_profile_phone_number(
                user_id=cmd.user_id,
                phone_number=normalized_phone,
            )
