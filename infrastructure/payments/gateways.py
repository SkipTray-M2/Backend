"""HTTP gateway adapter for Zoho Payments with org-scoped OAuth token caching."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
import hashlib
import json
import math
import os
import threading
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

from django.conf import settings as django_settings
from django.core.cache import cache as django_cache

from application.payments.ports import (
    GatewayAdapterError,
    GatewaySessionResult,
    GatewayStatusResult,
)

GATEWAY_TIMEOUT_SECONDS = 10
DEFAULT_ZOHO_PAY_BASE_URL = "https://payments.zoho.in/api/v1"
DEFAULT_ZOHO_OAUTH_TOKEN_URL = "https://accounts.zoho.in/oauth/v2/token"

_MAX_TOKEN_TTL_SECONDS = 3600
_FALLBACK_TOKEN_TTL_SECONDS = 300
_TOKEN_EXPIRY_SAFETY_MARGIN_SECONDS = 60

_PAID_STATUSES = frozenset({"PAID", "SUCCEEDED", "CAPTURED", "COMPLETED"})

_TOKEN_CACHE_LOCK = threading.Lock()
_LOCAL_TOKEN_CACHE: dict[str, dict[str, Any]] = {}
_ISSUED_CACHE_KEYS: set[str] = set()


def clear_zoho_token_cache() -> None:
    """Clear all cached Zoho OAuth access tokens across process and Django caches."""
    with _TOKEN_CACHE_LOCK:
        keys = list(_ISSUED_CACHE_KEYS)
        _LOCAL_TOKEN_CACHE.clear()
        _ISSUED_CACHE_KEYS.clear()
    if django_settings.configured:
        for key in keys:
            django_cache.delete(key)


def _read_config(name: str, default: str = "") -> str:
    """Read config from os.environ first (if explicitly set), then Django settings."""
    if name in os.environ:
        val = (os.environ.get(name) or "").strip()
        return val if val else default
    if django_settings.configured:
        val = getattr(django_settings, name, "")
        if val is not None:
            cleaned = str(val).strip()
            if cleaned:
                return cleaned
    return default


def _require_config(name: str, *, provider: str, explicit: str | None = None) -> str:
    """Read a required configuration value or raise GatewayAdapterError."""
    value = (explicit or "").strip() if explicit is not None else _read_config(name)
    if not value:
        raise GatewayAdapterError(
            f"Missing required configuration: {name}",
            provider=provider,
        )
    return value


def _resolve_oauth_token_url(base_url: str) -> str:
    """Resolve Zoho OAuth token URL for the configured region (defaulting to India .in)."""
    explicit_oauth = _read_config("ZOHO_PAY_OAUTH_URL")
    if explicit_oauth:
        return explicit_oauth
    parsed = urllib.parse.urlparse(base_url)
    host = (parsed.hostname or "").lower()
    if host.endswith(".zoho.in") or host == "zoho.in":
        return "https://accounts.zoho.in/oauth/v2/token"
    if host.endswith(".zoho.eu"):
        return "https://accounts.zoho.eu/oauth/v2/token"
    if host.endswith(".zoho.com.au"):
        return "https://accounts.zoho.com.au/oauth/v2/token"
    if host.endswith(".zoho.jp"):
        return "https://accounts.zoho.jp/oauth/v2/token"
    if host.endswith(".zoho.com"):
        return "https://accounts.zoho.com/oauth/v2/token"
    return DEFAULT_ZOHO_OAUTH_TOKEN_URL


def _compute_effective_cache_ttl(raw_expires_in: Any) -> int:
    """
    Compute defensive cache TTL (in seconds) with clamping and safety margin.

    - Zero, negative, or <= safety margin values return 0 (token must not be cached).
    - Missing or malformed values use a conservative fallback minus safety margin.
    - Valid values are clamped to _MAX_TOKEN_TTL_SECONDS minus safety margin.
    """
    if raw_expires_in is None or (isinstance(raw_expires_in, str) and not raw_expires_in.strip()):
        return max(0, _FALLBACK_TOKEN_TTL_SECONDS - _TOKEN_EXPIRY_SAFETY_MARGIN_SECONDS)

    if isinstance(raw_expires_in, bool):
        return max(0, _FALLBACK_TOKEN_TTL_SECONDS - _TOKEN_EXPIRY_SAFETY_MARGIN_SECONDS)

    try:
        numeric = float(raw_expires_in)
    except (TypeError, ValueError):
        return max(0, _FALLBACK_TOKEN_TTL_SECONDS - _TOKEN_EXPIRY_SAFETY_MARGIN_SECONDS)

    if not math.isfinite(numeric):
        return max(0, _FALLBACK_TOKEN_TTL_SECONDS - _TOKEN_EXPIRY_SAFETY_MARGIN_SECONDS)

    if numeric <= 0:
        return 0

    clamped = min(int(numeric), _MAX_TOKEN_TTL_SECONDS)
    if clamped <= _TOKEN_EXPIRY_SAFETY_MARGIN_SECONDS:
        return 0
    return clamped - _TOKEN_EXPIRY_SAFETY_MARGIN_SECONDS


def _build_org_cache_key(*, account_id: str, oauth_url: str, client_id: str, refresh_token: str) -> str:
    """Build an organization-scoped cache key without exposing secret material."""
    safe_org = urllib.parse.quote(account_id, safe="")
    cred_hash = hashlib.sha256(
        f"{oauth_url}|{client_id}|{refresh_token}".encode("utf-8")
    ).hexdigest()[:16]
    return f"zoho_pay:oauth_token:{safe_org}:{cred_hash}"


def _scrub_secret_values(text: str, secrets: tuple[str, ...]) -> str:
    """Redact any secret substrings from error descriptions."""
    cleaned = text
    for secret in secrets:
        if secret and secret in cleaned:
            cleaned = cleaned.replace(secret, "[REDACTED]")
    return cleaned


def _paise_to_rupees_decimal(amount_paise: int, *, provider: str) -> Decimal:
    """Convert positive integer paise to a two-decimal rupee amount."""
    if isinstance(amount_paise, bool) or not isinstance(amount_paise, int) or amount_paise <= 0:
        raise GatewayAdapterError(
            f"Invalid amount_paise={amount_paise!r}; expected positive integer.",
            provider=provider,
        )
    return (Decimal(amount_paise) / Decimal(100)).quantize(Decimal("0.01"))


def _rupees_to_paise(raw_amount: Any, *, provider: str) -> int:
    """Convert a major-unit currency amount (rupees) to integer paise."""
    if raw_amount is None or isinstance(raw_amount, bool):
        raise GatewayAdapterError(
            f"Missing or invalid paid amount from {provider}: {raw_amount!r}",
            provider=provider,
        )
    try:
        rupees = Decimal(str(raw_amount))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise GatewayAdapterError(
            f"Malformed paid amount from {provider}: {raw_amount!r}",
            provider=provider,
        ) from exc
    return int((rupees * Decimal(100)).to_integral_value(rounding=ROUND_HALF_UP))


def _perform_json_request(
    *,
    provider: str,
    method: str,
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any] | None = None,
    redacted_secrets: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Send an HTTP JSON request with timeout=10 and normalize gateway errors."""
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    request_headers = {"Accept": "application/json", **headers}
    if body is not None:
        request_headers.setdefault("Content-Type", "application/json")

    request = urllib.request.Request(
        url=url,
        data=body,
        headers=request_headers,
        method=method,
    )

    try:
        with urllib.request.urlopen(request, timeout=GATEWAY_TIMEOUT_SECONDS) as response:
            status_code = getattr(response, "status", None)
            if status_code is None and hasattr(response, "getcode"):
                status_code = response.getcode()
            if isinstance(status_code, int) and not (200 <= status_code < 300):
                raise GatewayAdapterError(
                    f"{provider} returned non-2xx HTTP status {status_code}",
                    status_code=status_code,
                    provider=provider,
                )
            raw_body = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        detail = ""
        if getattr(exc, "fp", None) is not None:
            detail = _scrub_secret_values(
                exc.read().decode("utf-8", errors="replace").strip(),
                redacted_secrets,
            )
        suffix = f": {detail}" if detail else ""
        raise GatewayAdapterError(
            f"{provider} HTTP error {exc.code}{suffix}",
            status_code=exc.code,
            provider=provider,
        ) from exc
    except (TimeoutError, urllib.error.URLError) as exc:
        safe_exc = _scrub_secret_values(str(exc), redacted_secrets)
        raise GatewayAdapterError(
            f"{provider} request failed or timed out: {safe_exc}",
            provider=provider,
        ) from exc

    try:
        parsed = json.loads(raw_body)
    except json.JSONDecodeError as exc:
        raise GatewayAdapterError(
            f"{provider} returned invalid JSON response",
            provider=provider,
        ) from exc

    if not isinstance(parsed, dict):
        raise GatewayAdapterError(
            f"{provider} returned non-object JSON response",
            provider=provider,
        )
    return parsed


def _extract_transaction_reference(
    status_obj: dict[str, Any],
    root_data: dict[str, Any],
    *,
    provider_order_id: str,
) -> str | None:
    """Extract gateway transaction reference number from status payload if available."""
    candidate_containers: list[dict[str, Any]] = [status_obj]
    payments_list = status_obj.get("payments")
    if isinstance(payments_list, list) and payments_list:
        first_payment = payments_list[0]
        if isinstance(first_payment, dict):
            candidate_containers.append(first_payment)
    if root_data is not status_obj:
        candidate_containers.append(root_data)

    for container in candidate_containers:
        for key in (
            "transaction_reference_number",
            "payment_id",
            "transaction_id",
            "bank_reference_number",
            "reference_number",
            "rrn",
            "utr",
        ):
            raw_val = container.get(key)
            if raw_val is not None:
                cleaned = str(raw_val).strip()
                if cleaned and cleaned != provider_order_id:
                    return cleaned
    return None


class ZohoPaymentsAdapter:
    """PaymentGatewayPort implementation for Zoho Payments (India .in region)."""

    provider = "ZOHO_PAY"

    def __init__(
        self,
        *,
        client_id: str | None = None,
        client_secret: str | None = None,
        refresh_token: str | None = None,
        account_id: str | None = None,
        base_url: str | None = None,
        oauth_url: str | None = None,
        api_key: str | None = None,
    ) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._refresh_token = refresh_token
        self._account_id = account_id
        self._base_url = base_url
        self._oauth_url = oauth_url
        self._api_key = api_key

    @staticmethod
    def clear_token_cache() -> None:
        """Clear cached Zoho OAuth tokens."""
        clear_zoho_token_cache()

    def _get_cached_token(self, cache_key: str) -> str | None:
        now_monotonic = time.monotonic()
        now_epoch = time.time()
        with _TOKEN_CACHE_LOCK:
            local_entry = _LOCAL_TOKEN_CACHE.get(cache_key)
            if isinstance(local_entry, dict):
                token = local_entry.get("access_token")
                created_at = local_entry.get("created_at")
                refresh_at = local_entry.get("refresh_at")
                if (
                    isinstance(token, str)
                    and token
                    and isinstance(created_at, (int, float))
                    and isinstance(refresh_at, (int, float))
                    and created_at <= now_monotonic < refresh_at
                ):
                    return token
                _LOCAL_TOKEN_CACHE.pop(cache_key, None)
                _ISSUED_CACHE_KEYS.discard(cache_key)

            if django_settings.configured:
                remote_entry = django_cache.get(cache_key)
                if isinstance(remote_entry, dict):
                    token = remote_entry.get("access_token")
                    expires_at_epoch = remote_entry.get("expires_at_epoch")
                    if (
                        isinstance(token, str)
                        and token
                        and isinstance(expires_at_epoch, (int, float))
                        and now_epoch < expires_at_epoch
                    ):
                        remaining = max(1.0, float(expires_at_epoch) - now_epoch)
                        _LOCAL_TOKEN_CACHE[cache_key] = {
                            "access_token": token,
                            "created_at": now_monotonic,
                            "refresh_at": now_monotonic + remaining,
                        }
                        _ISSUED_CACHE_KEYS.add(cache_key)
                        return token
                django_cache.delete(cache_key)
        return None

    def _set_cached_token(self, cache_key: str, *, access_token: str, effective_ttl: int) -> None:
        if not access_token or effective_ttl <= 0:
            return
        now_monotonic = time.monotonic()
        now_epoch = time.time()
        local_entry = {
            "access_token": access_token,
            "created_at": now_monotonic,
            "refresh_at": now_monotonic + effective_ttl,
        }
        remote_entry = {
            "access_token": access_token,
            "expires_at_epoch": now_epoch + effective_ttl,
        }
        with _TOKEN_CACHE_LOCK:
            _LOCAL_TOKEN_CACHE[cache_key] = local_entry
            _ISSUED_CACHE_KEYS.add(cache_key)
            if django_settings.configured:
                django_cache.set(cache_key, remote_entry, timeout=effective_ttl)

    def _invalidate_cached_token(self, cache_key: str) -> None:
        with _TOKEN_CACHE_LOCK:
            _LOCAL_TOKEN_CACHE.pop(cache_key, None)
            _ISSUED_CACHE_KEYS.discard(cache_key)
        if django_settings.configured:
            django_cache.delete(cache_key)

    def _exchange_refresh_token(
        self,
        *,
        oauth_url: str,
        client_id: str,
        client_secret: str,
        refresh_token: str,
        account_id: str,
    ) -> tuple[str, int]:
        """Exchange a Zoho refresh token for an organization-scoped access token."""
        form_encoded = urllib.parse.urlencode(
            {
                "grant_type": "refresh_token",
                "client_id": client_id,
                "client_secret": client_secret,
                "refresh_token": refresh_token,
                "soid": f"zohopay.{account_id}",
            }
        ).encode("utf-8")
        request = urllib.request.Request(
            url=oauth_url,
            data=form_encoded,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
            },
            method="POST",
        )
        redacted = (client_secret, refresh_token, client_id)

        try:
            with urllib.request.urlopen(request, timeout=GATEWAY_TIMEOUT_SECONDS) as response:
                status_code = getattr(response, "status", None)
                if status_code is None and hasattr(response, "getcode"):
                    status_code = response.getcode()
                if isinstance(status_code, int) and not (200 <= status_code < 300):
                    raise GatewayAdapterError(
                        f"{self.provider} OAuth token exchange returned HTTP {status_code}",
                        status_code=status_code,
                        provider=self.provider,
                    )
                raw_body = response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            raise GatewayAdapterError(
                f"{self.provider} OAuth token exchange HTTP error {exc.code}",
                status_code=exc.code,
                provider=self.provider,
            ) from exc
        except (TimeoutError, urllib.error.URLError) as exc:
            safe_exc = _scrub_secret_values(str(exc), redacted)
            raise GatewayAdapterError(
                f"{self.provider} OAuth token exchange failed or timed out: {safe_exc}",
                provider=self.provider,
            ) from exc

        try:
            parsed = json.loads(raw_body)
        except json.JSONDecodeError as exc:
            raise GatewayAdapterError(
                f"{self.provider} OAuth token endpoint returned invalid JSON response",
                provider=self.provider,
            ) from exc

        if not isinstance(parsed, dict):
            raise GatewayAdapterError(
                f"{self.provider} OAuth token endpoint returned non-object JSON response",
                provider=self.provider,
            )

        if parsed.get("error"):
            safe_error = _scrub_secret_values(str(parsed.get("error")), redacted)
            raise GatewayAdapterError(
                f"{self.provider} OAuth token exchange failed: {safe_error}",
                provider=self.provider,
            )

        raw_token = parsed.get("access_token")
        if not isinstance(raw_token, str) or not raw_token.strip():
            raise GatewayAdapterError(
                f"{self.provider} OAuth response missing valid access_token",
                provider=self.provider,
            )
        access_token = raw_token.strip()
        effective_ttl = _compute_effective_cache_ttl(parsed.get("expires_in"))
        return access_token, effective_ttl

    def _get_access_token(
        self,
        *,
        account_id: str,
        base_url: str,
        force_refresh: bool = False,
    ) -> tuple[str, str | None, bool, tuple[str, ...]]:
        """
        Resolve access token for the target organization.

        Returns (access_token, cache_key_or_none, used_oauth, secrets_to_redact).
        """
        client_id = (
            self._client_id.strip()
            if self._client_id is not None
            else _read_config("ZOHO_PAY_CLIENT_ID")
        )
        client_secret = (
            self._client_secret.strip()
            if self._client_secret is not None
            else _read_config("ZOHO_PAY_CLIENT_SECRET")
        )
        refresh_token = (
            self._refresh_token.strip()
            if self._refresh_token is not None
            else _read_config("ZOHO_PAY_REFRESH_TOKEN")
        )
        legacy_api_key = (
            self._api_key.strip()
            if self._api_key is not None
            else _read_config("ZOHO_PAY_API_KEY")
        )

        # Fallback to static ZOHO_PAY_API_KEY only when no OAuth credentials are configured.
        if not any((client_id, client_secret, refresh_token)) and legacy_api_key:
            return legacy_api_key, None, False, (legacy_api_key,)

        req_client_id = _require_config(
            "ZOHO_PAY_CLIENT_ID",
            provider=self.provider,
            explicit=client_id,
        )
        req_client_secret = _require_config(
            "ZOHO_PAY_CLIENT_SECRET",
            provider=self.provider,
            explicit=client_secret,
        )
        req_refresh_token = _require_config(
            "ZOHO_PAY_REFRESH_TOKEN",
            provider=self.provider,
            explicit=refresh_token,
        )

        oauth_url = (
            self._oauth_url.strip()
            if self._oauth_url is not None
            else _resolve_oauth_token_url(base_url)
        )
        cache_key = _build_org_cache_key(
            account_id=account_id,
            oauth_url=oauth_url,
            client_id=req_client_id,
            refresh_token=req_refresh_token,
        )

        if not force_refresh:
            cached = self._get_cached_token(cache_key)
            if cached is not None:
                return (
                    cached,
                    cache_key,
                    True,
                    (req_client_secret, req_refresh_token, cached),
                )

        access_token, effective_ttl = self._exchange_refresh_token(
            oauth_url=oauth_url,
            client_id=req_client_id,
            client_secret=req_client_secret,
            refresh_token=req_refresh_token,
            account_id=account_id,
        )
        if effective_ttl > 0:
            self._set_cached_token(
                cache_key,
                access_token=access_token,
                effective_ttl=effective_ttl,
            )
        return (
            access_token,
            cache_key,
            True,
            (req_client_secret, req_refresh_token, access_token),
        )

    def _config(
        self,
        *,
        account_id: str | None = None,
        force_refresh: bool = False,
    ) -> tuple[str, str, dict[str, str], str | None, bool, tuple[str, ...]]:
        resolved_account_id = _require_config(
            "ZOHO_PAY_ACCOUNT_ID",
            provider=self.provider,
            explicit=account_id if account_id is not None else self._account_id,
        )
        raw_base_url = (
            self._base_url.strip()
            if self._base_url is not None
            else (_read_config("ZOHO_PAY_BASE_URL", DEFAULT_ZOHO_PAY_BASE_URL))
        )
        base_url = (raw_base_url or DEFAULT_ZOHO_PAY_BASE_URL).rstrip("/")

        access_token, cache_key, used_oauth, secrets = self._get_access_token(
            account_id=resolved_account_id,
            base_url=base_url,
            force_refresh=force_refresh,
        )
        headers = {
            "Authorization": f"Zoho-oauthtoken {access_token}",
        }
        return base_url, resolved_account_id, headers, cache_key, used_oauth, secrets

    def _request_zoho(
        self,
        *,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        account_id: str | None = None,
    ) -> dict[str, Any]:
        for attempt in (0, 1):
            base_url, resolved_account_id, headers, cache_key, used_oauth, secrets = self._config(
                account_id=account_id,
                force_refresh=(attempt == 1),
            )
            encoded_account_id = urllib.parse.quote(resolved_account_id, safe="")
            separator = "&" if "?" in path else "?"
            url = f"{base_url}/{path.lstrip('/')}{separator}account_id={encoded_account_id}"
            try:
                data = _perform_json_request(
                    provider=self.provider,
                    method=method,
                    url=url,
                    headers=headers,
                    payload=payload,
                    redacted_secrets=secrets,
                )
                break
            except GatewayAdapterError as exc:
                if exc.status_code == 401 and used_oauth and attempt == 0 and cache_key:
                    self._invalidate_cached_token(cache_key)
                    continue
                raise

        code = data.get("code")
        if code not in (None, 0, "0"):
            message = _scrub_secret_values(
                str(data.get("message") or f"error code {code}"),
                secrets,
            )
            raise GatewayAdapterError(
                f"{self.provider} returned error: {message}",
                provider=self.provider,
            )
        return data

    def create_session(
        self,
        *,
        provider_order_id: str,
        amount_paise: int,
        currency: str,
        customer_id: str,
        customer_phone: str,
        account_id: str | None = None,
    ) -> GatewaySessionResult:
        """Create a Zoho Payments checkout session."""
        amount_str = f"{_paise_to_rupees_decimal(amount_paise, provider=self.provider):.2f}"
        data = self._request_zoho(
            method="POST",
            path="paymentsessions",
            account_id=account_id,
            payload={
                "amount": amount_str,
                "currency": currency,
                "reference_id": provider_order_id,
                "meta_data": [
                    {"key": "provider_order_id", "value": provider_order_id},
                    {"key": "customer_id", "value": customer_id},
                    {"key": "customer_phone", "value": customer_phone},
                ],
            },
        )
        session_obj = data.get("payments_session") or data.get("payment_link") or data
        if not isinstance(session_obj, dict):
            raise GatewayAdapterError(
                "Zoho Payments response has invalid session payload",
                provider=self.provider,
            )
        payment_session_id = str(
            session_obj.get("payments_session_id")
            or session_obj.get("payment_session_id")
            or session_obj.get("payment_link_id")
            or ""
        )
        if not payment_session_id:
            raise GatewayAdapterError(
                "Zoho Payments response missing payment session identifier",
                provider=self.provider,
            )
        return GatewaySessionResult(
            provider_order_id=str(
                session_obj.get("reference_id")
                or session_obj.get("provider_order_id")
                or provider_order_id
            ),
            payment_session_id=payment_session_id,
            upi_uri=str(session_obj.get("upi_uri") or ""),
            payment_url=str(session_obj.get("payment_url") or session_obj.get("url") or ""),
        )

    def fetch_status(
        self,
        *,
        provider_order_id: str,
        account_id: str | None = None,
    ) -> GatewayStatusResult:
        """Fetch current Zoho Payments session/payment status."""
        encoded_order_id = urllib.parse.quote(provider_order_id, safe="")
        data = self._request_zoho(
            method="GET",
            path=f"paymentsessions/{encoded_order_id}",
            account_id=account_id,
        )
        status_obj = (
            data.get("payments_session")
            or data.get("payment")
            or data.get("payment_link")
            or data
        )
        if not isinstance(status_obj, dict):
            raise GatewayAdapterError(
                "Zoho Payments response has invalid status payload",
                provider=self.provider,
            )
        raw_status = str(status_obj.get("status") or "")
        is_paid = raw_status.strip().upper() in _PAID_STATUSES
        paid_amount_paise: int | None = None
        if is_paid:
            raw_paid = status_obj.get("paid_amount")
            if raw_paid is None:
                raw_paid = status_obj.get("amount")
            if raw_paid is None:
                raw_paid = status_obj.get("payment_amount")
            paid_amount_paise = _rupees_to_paise(raw_paid, provider=self.provider)
        resolved_provider_order_id = str(
            status_obj.get("reference_id")
            or status_obj.get("provider_order_id")
            or provider_order_id
        )
        tx_ref = _extract_transaction_reference(
            status_obj,
            data,
            provider_order_id=resolved_provider_order_id,
        )
        return GatewayStatusResult(
            provider_order_id=resolved_provider_order_id,
            raw_status=raw_status,
            is_paid=is_paid,
            paid_amount_paise=paid_amount_paise,
            currency=str(status_obj.get("currency") or "INR"),
            transaction_reference_number=tx_ref,
        )

    def initiate_refund(
        self,
        *,
        provider_order_id: str,
        refund_id: str,
        amount_paise: int,
        reason: str,
        account_id: str | None = None,
    ) -> str:
        """Initiate a Zoho Payments refund and return the refund reference ID."""
        encoded_order_id = urllib.parse.quote(provider_order_id, safe="")
        amount_str = f"{_paise_to_rupees_decimal(amount_paise, provider=self.provider):.2f}"
        data = self._request_zoho(
            method="POST",
            path=f"payments/{encoded_order_id}/refunds",
            account_id=account_id,
            payload={
                "amount": amount_str,
                "refund_id": refund_id,
                "reason": reason,
                "type": "initiated_by_merchant",
                "description": reason,
            },
        )
        refund_obj = data.get("refund") or data
        if not isinstance(refund_obj, dict):
            raise GatewayAdapterError(
                "Zoho Payments refund response has invalid payload",
                provider=self.provider,
            )
        refund_ref = str(
            refund_obj.get("refund_id") or refund_obj.get("reference_number") or ""
        )
        if not refund_ref:
            raise GatewayAdapterError(
                "Zoho Payments refund response missing refund_id",
                provider=self.provider,
            )
        return refund_ref
