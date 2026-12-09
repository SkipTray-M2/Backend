"""DRF throttling and trusted proxy client-IP extraction for payment APIs."""

from __future__ import annotations

import hashlib
import ipaddress
import logging
import math

from django.conf import settings as django_settings
from django.core.cache import caches
from django.core.exceptions import ImproperlyConfigured
from rest_framework.settings import api_settings
from rest_framework.throttling import SimpleRateThrottle

logger = logging.getLogger(__name__)


def _parse_ip(candidate: str | None) -> str | None:
    cleaned = (candidate or "").strip()
    if not cleaned:
        return None
    try:
        return ipaddress.ip_address(cleaned).compressed
    except ValueError:
        return None


def get_trusted_client_ip(request) -> str | None:
    """
    Extract the trusted client IP without trusting spoofed forwarding headers.

    When NUM_PROXIES > 0 (e.g., Cloud Run GFE appending 1 trusted hop), selects from
    the right end of X-Forwarded-For (`parts[-min(num_proxies, len(parts))]`) and falls
    back to REMOTE_ADDR if invalid or absent. When NUM_PROXIES <= 0, uses REMOTE_ADDR only.
    """
    raw_proxies = api_settings.NUM_PROXIES
    try:
        num_proxies = max(0, int(raw_proxies)) if raw_proxies is not None else 0
    except (TypeError, ValueError):
        num_proxies = 0

    remote_addr = (request.META.get("REMOTE_ADDR") or "").strip() or None
    parsed_remote = _parse_ip(remote_addr) or remote_addr

    if num_proxies == 0:
        return parsed_remote

    xff = request.headers.get("X-Forwarded-For") or request.META.get("HTTP_X_FORWARDED_FOR") or ""
    parts = [part.strip() for part in xff.split(",") if part.strip()]
    if not parts:
        return parsed_remote

    candidate = parts[-min(num_proxies, len(parts))]
    parsed_xff = _parse_ip(candidate)
    return parsed_xff if parsed_xff is not None else parsed_remote


class _BaseAtomicPaymentThrottle(SimpleRateThrottle):
    """Atomic shared-cache bucket throttle with hashed keys and explicit outage policy."""

    scope: str = ""

    def __init__(self) -> None:
        self._wait_seconds: int | None = None
        super().__init__()

    @property
    def cache(self):
        return caches["default"]

    def get_rate(self) -> str | None:
        if not getattr(self, "scope", None):
            raise ImproperlyConfigured(
                f"You must set '.scope' or '.rate' for '{self.__class__.__name__}'."
            )
        rates = api_settings.DEFAULT_THROTTLE_RATES or {}
        if self.scope not in rates:
            raise ImproperlyConfigured(f"No default throttle rate set for '{self.scope}' scope.")
        return rates[self.scope]

    def _resolve_ident(self, request, view) -> str | None:
        raise NotImplementedError

    def _build_window_key(self, ident: str, bucket: int) -> str:
        digest = hashlib.sha256(f"{self.scope}:{ident}".encode()).hexdigest()[:32]
        return f"rl:{self.scope}:{digest}:{bucket}"

    def allow_request(self, request, view) -> bool:
        if self.rate is None or self.num_requests is None or self.duration is None:
            return True

        ident = self._resolve_ident(request, view)
        if not ident:
            return True

        now = self.timer()
        bucket = int(now // self.duration)
        key = self._build_window_key(ident, bucket)
        timeout = int(self.duration) + 1
        reset_seconds = max(1, math.ceil(self.duration - (now % self.duration)))

        try:
            self.cache.add(key, 0, timeout=timeout)
            try:
                count = self.cache.incr(key)
            except ValueError:
                if self.cache.add(key, 1, timeout=timeout):
                    count = 1
                else:
                    count = self.cache.incr(key)
        except Exception as exc:
            fail_open = bool(getattr(django_settings, "THROTTLE_FAIL_OPEN", True))
            logger.warning(
                "Payment rate-limit cache error for scope=%s (%s); fail_open=%s",
                self.scope,
                type(exc).__name__,
                fail_open,
            )
            if fail_open:
                return True
            self._wait_seconds = reset_seconds
            return self.throttle_failure()

        if count > self.num_requests:
            self._wait_seconds = reset_seconds
            return self.throttle_failure()
        return True

    def wait(self) -> int | None:
        return self._wait_seconds


class PaymentIntentUserThrottle(_BaseAtomicPaymentThrottle):
    """Per-authenticated-user throttle for POST /api/v1/payments/intents/."""

    scope = "payment_intent_user"

    def _resolve_ident(self, request, view) -> str | None:
        user = getattr(request, "user", None)
        if user is not None and getattr(user, "is_authenticated", False):
            user_pk = getattr(user, "pk", None) or getattr(user, "id", None)
            if user_pk is not None:
                return str(user_pk)
        return None


class PaymentIntentIPThrottle(_BaseAtomicPaymentThrottle):
    """Per-client-IP throttle applying to BOTH authenticated and anonymous intent requests."""

    scope = "payment_intent_ip"

    def _resolve_ident(self, request, view) -> str | None:
        return get_trusted_client_ip(request)


class ZohoWebhookIPThrottle(_BaseAtomicPaymentThrottle):
    """Per-client-IP throttle for POST /api/v1/payments/webhooks/zoho/."""

    scope = "zoho_webhook_ip"

    def _resolve_ident(self, request, view) -> str | None:
        return get_trusted_client_ip(request)
