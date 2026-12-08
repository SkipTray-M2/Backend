"""HTTP gateway adapter for Zoho Payments."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from application.payments.ports import (
    GatewayAdapterError,
    GatewaySessionResult,
    GatewayStatusResult,
)

GATEWAY_TIMEOUT_SECONDS = 10

_PAID_STATUSES = frozenset({"PAID", "SUCCEEDED", "CAPTURED", "COMPLETED"})


def _require_env(name: str, *, provider: str) -> str:
    """Read a required environment variable via os.getenv or raise GatewayAdapterError."""
    value = (os.getenv(name) or "").strip()
    if not value:
        raise GatewayAdapterError(
            f"Missing required environment variable: {name}",
            provider=provider,
        )
    return value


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
            detail = exc.read().decode("utf-8", errors="replace").strip()
        suffix = f": {detail}" if detail else ""
        raise GatewayAdapterError(
            f"{provider} HTTP error {exc.code}{suffix}",
            status_code=exc.code,
            provider=provider,
        ) from exc
    except (TimeoutError, urllib.error.URLError) as exc:
        raise GatewayAdapterError(
            f"{provider} request failed or timed out: {exc}",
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


class ZohoPaymentsAdapter:
    """PaymentGatewayPort implementation for Zoho Payments."""

    provider = "ZOHO_PAY"

    def _config(self) -> tuple[str, str, dict[str, str]]:
        api_key = _require_env("ZOHO_PAY_API_KEY", provider=self.provider)
        account_id = _require_env("ZOHO_PAY_ACCOUNT_ID", provider=self.provider)
        base_url = _require_env("ZOHO_PAY_BASE_URL", provider=self.provider).rstrip("/")
        headers = {
            "Authorization": f"Zoho-oauthtoken {api_key}",
        }
        return base_url, account_id, headers

    def _request_zoho(
        self,
        *,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        base_url, account_id, headers = self._config()
        encoded_account_id = urllib.parse.quote(account_id, safe="")
        separator = "&" if "?" in path else "?"
        url = f"{base_url}/{path.lstrip('/')}{separator}account_id={encoded_account_id}"
        data = _perform_json_request(
            provider=self.provider,
            method=method,
            url=url,
            headers=headers,
            payload=payload,
        )
        code = data.get("code")
        if code not in (None, 0, "0"):
            message = str(data.get("message") or f"error code {code}")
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
    ) -> GatewaySessionResult:
        """Create a Zoho Payments checkout session."""
        amount_str = f"{_paise_to_rupees_decimal(amount_paise, provider=self.provider):.2f}"
        data = self._request_zoho(
            method="POST",
            path="paymentsessions",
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

    def fetch_status(self, *, provider_order_id: str) -> GatewayStatusResult:
        """Fetch current Zoho Payments session/payment status."""
        encoded_order_id = urllib.parse.quote(provider_order_id, safe="")
        data = self._request_zoho(
            method="GET",
            path=f"paymentsessions/{encoded_order_id}",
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
        return GatewayStatusResult(
            provider_order_id=str(
                status_obj.get("reference_id")
                or status_obj.get("provider_order_id")
                or provider_order_id
            ),
            raw_status=raw_status,
            is_paid=is_paid,
            paid_amount_paise=paid_amount_paise,
            currency=str(status_obj.get("currency") or "INR"),
        )

    def initiate_refund(
        self,
        *,
        provider_order_id: str,
        refund_id: str,
        amount_paise: int,
        reason: str,
    ) -> str:
        """Initiate a Zoho Payments refund and return the refund reference ID."""
        encoded_order_id = urllib.parse.quote(provider_order_id, safe="")
        amount_str = f"{_paise_to_rupees_decimal(amount_paise, provider=self.provider):.2f}"
        data = self._request_zoho(
            method="POST",
            path=f"payments/{encoded_order_id}/refunds",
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
