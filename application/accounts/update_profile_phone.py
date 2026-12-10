"""Use case for updating the authenticated user's profile phone number."""

from __future__ import annotations

from typing import Any, Protocol
from uuid import UUID

from domain.common.exceptions import NotFoundDomainException, ValidationDomainException


class ProfilePhoneRepository(Protocol):
    def update_profile_phone(self, *, user_id: UUID, phone: str) -> dict[str, Any]: ...


class UpdateProfilePhoneUseCase:
    def __init__(self, repository: ProfilePhoneRepository) -> None:
        self._repository = repository

    def execute(self, *, user_id: UUID, phone: str) -> dict[str, Any]:
        normalized_phone = phone.strip()
        if not normalized_phone or len(normalized_phone) > 32:
            raise ValidationDomainException(
                "Phone number must contain between 1 and 32 characters.",
                code="INVALID_PHONE",
            )
        profile = self._repository.update_profile_phone(
            user_id=user_id,
            phone=normalized_phone,
        )
        if profile is None:
            raise NotFoundDomainException("Profile not found.", code="PROFILE_NOT_FOUND")
        return profile
