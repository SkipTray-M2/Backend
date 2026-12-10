"""Zoho Payments session creation adapter."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256
import json
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

from django.conf import settings
from django.core.cache import cache

from application.payments.ports import GatewayAdapterError

DEFAULT_BASE_URL = "https://payments.zoho.in/api/v1"
DEFAULT_OAUTH_URL = "https://accounts.zoho.in/oauth/v2/token"
GATEWAY_TIMEOUT_SECONDS = 10


@dataclass(frozen=True)
class ZohoSessionResult:
    provider_order_id: str
    payment_session_id: str
    upi_uri: str
    payment_url: str


class ZohoPaymentsAdapter:
    provider = "ZOHO_PAY"

    def create_session(
        self,
        *,
        provider_order_id: str,
        amount_paise: int,
        currency: str,
        customer_id: str,
        customer_phone: str,
    ) -> ZohoSessionResult:
        if amount_paise <= 0:
            raise GatewayAdapterError("Zoho Payments requires a positive amount.")
        if currency.upper() != "INR":
            raise GatewayAdapterError("Zoho Payments is configured for INR only.")

        account_id = _required_setting("ZOHO_PAY_ACCOUNT_ID")
        base_url = getattr(settings, "ZOHO_PAY_BASE_URL", DEFAULT_BASE_URL).rstrip("/")
        access_token = self._get_access_token(account_id=account_id)
        encoded_account_id = urllib.parse.quote(account_id, safe="")
        request = urllib.request.Request(
            url=f"{base_url}/paymentsessions?account_id={encoded_account_id}",
            data=json.dumps(
                {
                    "amount": f"{Decimal(amount_paise) / Decimal(100):.2f}",
                    "currency": currency.upper(),
                    "reference_id": provider_order_id,
                    "meta_data": [
                        {"key": "provider_order_id", "value": provider_order_id},
                        {"key": "customer_id", "value": customer_id},
                        {"key": "customer_phone", "value": customer_phone},
                    ],
                }
            ).encode("utf-8"),
            headers={
                "Authorization": f"Zoho-oauthtoken {access_token}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            method="POST",
        )
        response_data = _open_json(request)
        session = (
            response_data.get("payments_session")
            or response_data.get("payment_link")
            or response_data
        )
        if not isinstance(session, dict):
            raise GatewayAdapterError("Zoho Payments returned an invalid session response.")

        session_id = str(
            session.get("payments_session_id")
            or session.get("payment_session_id")
            or session.get("payment_link_id")
            or ""
        ).strip()
        if not session_id:
            raise GatewayAdapterError("Zoho Payments response omitted the session identifier.")
        return ZohoSessionResult(
            provider_order_id=str(
                session.get("reference_id")
                or session.get("provider_order_id")
                or provider_order_id
            ),
            payment_session_id=session_id,
            upi_uri=str(session.get("upi_uri") or ""),
            payment_url=str(session.get("payment_url") or session.get("url") or ""),
        )

    def _get_access_token(self, *, account_id: str) -> str:
        client_id = _required_setting("ZOHO_PAY_CLIENT_ID")
        client_secret = _required_setting("ZOHO_PAY_CLIENT_SECRET")
        refresh_token = _required_setting("ZOHO_PAY_REFRESH_TOKEN")
        cache_key = "zoho-access-" + sha256(
            f"{account_id}:{client_id}:{refresh_token}".encode("utf-8")
        ).hexdigest()
        cached_token = cache.get(cache_key)
        if isinstance(cached_token, str) and cached_token:
            return cached_token

        form_data = urllib.parse.urlencode(
            {
                "grant_type": "refresh_token",
                "client_id": client_id,
                "client_secret": client_secret,
                "refresh_token": refresh_token,
                "soid": f"zohopay.{account_id}",
            }
        ).encode("utf-8")
        request = urllib.request.Request(
            url=getattr(settings, "ZOHO_PAY_OAUTH_URL", DEFAULT_OAUTH_URL),
            data=form_data,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
            },
            method="POST",
        )
        response_data = _open_json(request)
        token = response_data.get("access_token")
        if not isinstance(token, str) or not token.strip():
            raise GatewayAdapterError("Zoho OAuth response omitted the access token.")
        try:
            cache_timeout = max(1, int(response_data.get("expires_in", 3600)) - 60)
        except (TypeError, ValueError):
            cache_timeout = 300
        cache.set(cache_key, token.strip(), timeout=cache_timeout)
        return token.strip()


def _required_setting(name: str) -> str:
    value = str(getattr(settings, name, "") or "").strip()
    if not value:
        raise GatewayAdapterError(f"{name} is not configured.")
    return value


def _open_json(request: urllib.request.Request) -> dict[str, Any]:
    try:
        with urllib.request.urlopen(request, timeout=GATEWAY_TIMEOUT_SECONDS) as response:
            raw_body = response.read().decode("utf-8")
    except UnicodeDecodeError as exc:
        raise GatewayAdapterError("Zoho Payments returned invalid text.") from exc
    except urllib.error.HTTPError as exc:
        raise GatewayAdapterError(f"Zoho Payments returned HTTP {exc.code}.") from exc
    except (TimeoutError, urllib.error.URLError) as exc:
        raise GatewayAdapterError("Zoho Payments request failed or timed out.") from exc
    try:
        payload = json.loads(raw_body)
    except json.JSONDecodeError as exc:
        raise GatewayAdapterError("Zoho Payments returned invalid JSON.") from exc
    if not isinstance(payload, dict):
        raise GatewayAdapterError("Zoho Payments returned an invalid response.")
    if payload.get("code") not in (None, 0, "0"):
        raise GatewayAdapterError("Zoho Payments rejected the request.")
    return payload
