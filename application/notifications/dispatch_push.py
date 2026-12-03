"""Reusable order notification persistence and asynchronous push dispatch service (PRD 1B — Dev 2)."""

from __future__ import annotations

import logging
from typing import Any, Callable
from uuid import UUID

from application.common.uow import UnitOfWork
from application.ports import NotificationRepository, PushNotificationGateway
from domain.common.exceptions import ValidationDomainException

logger = logging.getLogger(__name__)

__all__ = ["DispatchOrderNotification", "is_valid_push_token"]


def is_valid_push_token(token: Any) -> bool:
    """Validate push token shape without whitespace or control characters."""
    if not isinstance(token, str):
        return False
    cleaned = token.strip()
    if not cleaned or len(cleaned) > 512:
        return False
    return not any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in cleaned)


class DispatchOrderNotification:
    """Reusable service to record user_notifications and dispatch background push alerts."""

    def __init__(
        self,
        notification_repo: NotificationRepository,
        push_gateway: PushNotificationGateway,
        uow_factory: Callable[[], UnitOfWork] | None = None,
    ) -> None:
        self._notification_repo = notification_repo
        self._push_gateway = push_gateway
        self._uow_factory = uow_factory

    def execute(
        self,
        *,
        user_id: UUID,
        order_id: UUID | None,
        order_number: int | None,
        status: str,
        title: str,
        message: str,
        data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        cleaned_status = (status or "").strip()
        cleaned_title = (title or "").strip()
        cleaned_message = (message or "").strip()

        if not cleaned_status:
            raise ValidationDomainException("Notification status is required.", code="INVALID_NOTIFICATION")
        if not cleaned_title:
            raise ValidationDomainException("Notification title is required.", code="INVALID_NOTIFICATION")
        if not cleaned_message:
            raise ValidationDomainException("Notification message is required.", code="INVALID_NOTIFICATION")

        if self._uow_factory is not None:
            with self._uow_factory():
                notification = self._notification_repo.create_notification(
                    user_id=user_id,
                    order_id=order_id,
                    order_number=order_number,
                    status=cleaned_status,
                    title=cleaned_title,
                    message=cleaned_message,
                )
        else:
            notification = self._notification_repo.create_notification(
                user_id=user_id,
                order_id=order_id,
                order_number=order_number,
                status=cleaned_status,
                title=cleaned_title,
                message=cleaned_message,
            )

        push_payload = dict(data or {})
        if order_id is not None:
            push_payload.setdefault("order_id", str(order_id))
        push_payload.setdefault("status", cleaned_status)

        dispatched_count = self.dispatch_push_only(
            user_id=user_id,
            title=cleaned_title,
            body=cleaned_message,
            data=push_payload,
        )
        return {
            "notification": notification,
            "dispatched_count": dispatched_count,
        }

    def dispatch(self, **kwargs: Any) -> dict[str, Any]:
        """Alias for execute() for caller ergonomics across modules."""
        return self.execute(**kwargs)

    def dispatch_push_only(
        self,
        *,
        user_id: UUID,
        title: str,
        body: str,
        data: dict[str, Any] | None = None,
    ) -> int:
        """Fetch active tokens for a user and dispatch push alerts safely."""
        try:
            raw_tokens = self._notification_repo.list_user_device_tokens(user_id=user_id)
        except Exception as exc:
            logger.warning("Failed to fetch user device tokens: %s", type(exc).__name__)
            return 0

        deduped_tokens: list[str] = []
        seen: set[str] = set()
        for raw in raw_tokens or []:
            if not is_valid_push_token(raw):
                continue
            cleaned = raw.strip()
            if cleaned not in seen:
                seen.add(cleaned)
                deduped_tokens.append(cleaned)

        if not deduped_tokens:
            return 0

        try:
            self._push_gateway.send_push(
                tokens=deduped_tokens,
                title=title,
                body=body,
                data=data or {},
            )
            return len(deduped_tokens)
        except Exception as exc:
            logger.warning("Push notification dispatch failed: %s", type(exc).__name__)
            return 0
