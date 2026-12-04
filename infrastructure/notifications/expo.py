"""Expo Push Notification HTTP gateway."""

from __future__ import annotations

import json
import logging
from typing import Any
from urllib import error, request

from django.conf import settings

logger = logging.getLogger(__name__)


class ExpoPushGateway:
    """Dispatches push notifications via Expo Push API with safe fallback."""

    def __init__(self, push_url: str | None = None, timeout_seconds: float = 3.0) -> None:
        self._push_url = push_url or getattr(settings, "EXPO_PUSH_URL", "")
        self._timeout = timeout_seconds

    def send_push(
        self,
        *,
        tokens: list[str],
        title: str,
        body: str,
        data: dict[str, Any] | None = None,
    ) -> None:
        if not tokens or not self._push_url:
            return

        messages = [
            {
                "to": token,
                "sound": "default",
                "title": title,
                "body": body,
                "data": data or {},
            }
            for token in tokens
        ]
        payload = json.dumps(messages).encode("utf-8")
        req = request.Request(
            self._push_url,
            data=payload,
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            method="POST",
        )
        try:
            with request.urlopen(req, timeout=self._timeout) as resp:
                if resp.status >= 400:
                    logger.warning("Expo push API returned HTTP %s", resp.status)
        except (error.URLError, TimeoutError, OSError) as exc:
            logger.warning("Expo push dispatch failed: %s", type(exc).__name__)
