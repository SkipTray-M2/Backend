"""Asynchronous Expo/FCM push notification HTTP adapter (PRD 1B — Dev 2)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import logging
from typing import Any
from urllib import error, request

from django.conf import settings

logger = logging.getLogger(__name__)

_PUSH_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="skiptray-push")


def _is_valid_token(token: Any) -> bool:
    if not isinstance(token, str):
        return False
    cleaned = token.strip()
    if not cleaned or len(cleaned) > 512:
        return False
    return not any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in cleaned)


def _is_expo_token(token: str) -> bool:
    return token.startswith("ExponentPushToken[") or token.startswith("ExpoPushToken[")


class ExpoPushAdapter:
    """Dispatches Expo and optional FCM push notifications asynchronously and safely."""

    def __init__(
        self,
        *,
        push_url: str | None = None,
        fcm_url: str | None = None,
        fcm_server_key: str | None = None,
        timeout_seconds: float = 3.0,
        async_dispatch: bool = True,
    ) -> None:
        self._push_url = (push_url if push_url is not None else getattr(settings, "EXPO_PUSH_URL", "")) or ""
        self._fcm_url = (fcm_url if fcm_url is not None else getattr(settings, "FCM_PUSH_URL", "")) or ""
        self._fcm_server_key = (
            fcm_server_key if fcm_server_key is not None else getattr(settings, "FCM_SERVER_KEY", "")
        ) or ""
        self._timeout = timeout_seconds
        self._async_dispatch = async_dispatch

    def send_push(
        self,
        *,
        tokens: list[str],
        title: str,
        body: str,
        data: dict[str, Any] | None = None,
    ) -> None:
        clean_tokens = [t.strip() for t in (tokens or []) if _is_valid_token(t)]
        if not clean_tokens:
            return

        payload_data = dict(data or {})
        if self._async_dispatch:
            _PUSH_EXECUTOR.submit(self._deliver_safe, clean_tokens, title, body, payload_data)
        else:
            self._deliver_safe(clean_tokens, title, body, payload_data)

    def _deliver_safe(
        self,
        tokens: list[str],
        title: str,
        body: str,
        data: dict[str, Any],
    ) -> None:
        expo_tokens = [t for t in tokens if _is_expo_token(t) or not self._fcm_url]
        fcm_tokens = [t for t in tokens if not _is_expo_token(t) and bool(self._fcm_url)]

        if expo_tokens and self._push_url:
            self._send_expo_batch(expo_tokens, title, body, data)
        if fcm_tokens and self._fcm_url:
            self._send_fcm_batch(fcm_tokens, title, body, data)

    def _send_expo_batch(
        self,
        tokens: list[str],
        title: str,
        body: str,
        data: dict[str, Any],
    ) -> None:
        messages = [
            {
                "to": token,
                "sound": "default",
                "title": title,
                "body": body,
                "data": data,
            }
            for token in tokens
        ]
        req = request.Request(
            self._push_url,
            data=json.dumps(messages).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            method="POST",
        )
        try:
            with request.urlopen(req, timeout=self._timeout) as resp:
                raw_body = resp.read().decode("utf-8", errors="replace")
                if resp.status >= 400:
                    logger.warning("Expo push API returned HTTP %s", resp.status)
                    return
                self._inspect_expo_tickets(raw_body)
        except error.HTTPError as exc:
            logger.warning("Expo push HTTP error: status=%s", exc.code)
        except (error.URLError, TimeoutError, OSError, ValueError) as exc:
            logger.warning("Expo push dispatch failed: %s", type(exc).__name__)

    @staticmethod
    def _inspect_expo_tickets(raw_body: str) -> None:
        if not raw_body:
            return
        try:
            parsed = json.loads(raw_body)
        except ValueError:
            return
        tickets = parsed.get("data") if isinstance(parsed, dict) else None
        if not isinstance(tickets, list):
            return
        for ticket in tickets:
            if isinstance(ticket, dict) and ticket.get("status") == "error":
                details = ticket.get("details")
                err_code = details.get("error") if isinstance(details, dict) else "UNKNOWN"
                logger.warning("Expo push delivery ticket error: code=%s", err_code)

    def _send_fcm_batch(
        self,
        tokens: list[str],
        title: str,
        body: str,
        data: dict[str, Any],
    ) -> None:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if self._fcm_server_key:
            headers["Authorization"] = f"key={self._fcm_server_key}"

        payload = {
            "registration_ids": tokens,
            "notification": {"title": title, "body": body},
            "data": data,
        }
        req = request.Request(
            self._fcm_url,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with request.urlopen(req, timeout=self._timeout) as resp:
                if resp.status >= 400:
                    logger.warning("FCM push API returned HTTP %s", resp.status)
        except error.HTTPError as exc:
            logger.warning("FCM push HTTP error: status=%s", exc.code)
        except (error.URLError, TimeoutError, OSError, ValueError) as exc:
            logger.warning("FCM push dispatch failed: %s", type(exc).__name__)
