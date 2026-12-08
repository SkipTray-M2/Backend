"""Unit tests for payment gateway ports and Zoho Payments adapter."""

from __future__ import annotations

import ast
import io
import json
import os
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import MagicMock, patch

from application.payments.ports import (
    GatewayAdapterError,
    GatewaySessionResult,
    GatewayStatusResult,
    PaymentGatewayPort,
)
from infrastructure.payments.gateways import ZohoPaymentsAdapter

_ZOHO_ENV = {
    "ZOHO_PAY_API_KEY": "test-zoho-token",
    "ZOHO_PAY_ACCOUNT_ID": "acc_98765",
    "ZOHO_PAY_BASE_URL": "https://payments.zoho.in/api/v1",
}


def _mock_json_response(payload: dict, *, status: int = 200) -> MagicMock:
    """Build a mock urllib context-manager response returning JSON bytes."""
    response = MagicMock()
    response.status = status
    response.getcode.return_value = status
    response.read.return_value = json.dumps(payload).encode("utf-8")
    response.__enter__.return_value = response
    response.__exit__.return_value = False
    return response


def _http_error(*, url: str, code: int, body: str) -> urllib.error.HTTPError:
    """Build a urllib HTTPError with an encoded body stream."""
    return urllib.error.HTTPError(
        url=url,
        code=code,
        msg=f"HTTP {code}",
        hdrs=None,
        fp=io.BytesIO(body.encode("utf-8")),
    )


class PaymentPortsBoundaryTests(unittest.TestCase):
    """Verify Clean Architecture boundaries and Protocol compliance."""

    def test_ports_has_no_django_drf_orm_or_http_imports(self) -> None:
        ports_path = (
            Path(__file__).resolve().parent.parent
            / "application"
            / "payments"
            / "ports.py"
        )
        tree = ast.parse(ports_path.read_text(encoding="utf-8"))
        forbidden_roots = {"django", "rest_framework", "requests", "httpx", "urllib"}
        imported_roots: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported_roots.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported_roots.add(node.module.split(".")[0])
        self.assertTrue(imported_roots.isdisjoint(forbidden_roots), imported_roots)

    def test_adapters_satisfy_payment_gateway_port(self) -> None:
        self.assertIsInstance(ZohoPaymentsAdapter(), PaymentGatewayPort)


class ZohoPaymentsAdapterTests(unittest.TestCase):
    """Mocked unit tests for ZohoPaymentsAdapter."""

    @patch.dict(os.environ, _ZOHO_ENV, clear=True)
    @patch("infrastructure.payments.gateways.urllib.request.urlopen")
    def test_create_session_success(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _mock_json_response(
            {
                "code": 0,
                "message": "success",
                "payments_session": {
                    "payments_session_id": "30000002315107",
                    "reference_id": "zoho_ord_201",
                    "upi_uri": "upi://pay?pa=merchant@zoho&tr=zoho_ord_201",
                    "payment_url": "https://payments.zoho.in/checkout/30000002315107",
                },
            }
        )

        result = ZohoPaymentsAdapter().create_session(
            provider_order_id="zoho_ord_201",
            amount_paise=24975,
            currency="INR",
            customer_id="usr_99",
            customer_phone="9123456789",
        )

        self.assertEqual(
            result,
            GatewaySessionResult(
                provider_order_id="zoho_ord_201",
                payment_session_id="30000002315107",
                upi_uri="upi://pay?pa=merchant@zoho&tr=zoho_ord_201",
                payment_url="https://payments.zoho.in/checkout/30000002315107",
            ),
        )
        req = mock_urlopen.call_args.args[0]
        self.assertEqual(mock_urlopen.call_args.kwargs["timeout"], 10)
        self.assertEqual(
            req.full_url,
            "https://payments.zoho.in/api/v1/paymentsessions?account_id=acc_98765",
        )
        self.assertEqual(req.get_method(), "POST")
        headers = {k.lower(): v for k, v in req.header_items()}
        self.assertEqual(headers["authorization"], "Zoho-oauthtoken test-zoho-token")
        sent_body = json.loads(req.data.decode("utf-8"))
        self.assertEqual(sent_body["amount"], "249.75")
        self.assertEqual(sent_body["currency"], "INR")
        self.assertEqual(sent_body["reference_id"], "zoho_ord_201")

    @patch.dict(os.environ, _ZOHO_ENV, clear=True)
    @patch("infrastructure.payments.gateways.urllib.request.urlopen")
    def test_fetch_status_paid_vs_active(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.side_effect = [
            _mock_json_response(
                {
                    "code": 0,
                    "payments_session": {
                        "reference_id": "zoho_ord_201",
                        "status": "PAID",
                        "amount": "249.75",
                        "currency": "INR",
                    },
                }
            ),
            _mock_json_response(
                {
                    "code": 0,
                    "payments_session": {
                        "reference_id": "zoho_ord_202",
                        "status": "ACTIVE",
                        "amount": "249.75",
                        "currency": "INR",
                    },
                }
            ),
        ]

        adapter = ZohoPaymentsAdapter()
        paid = adapter.fetch_status(provider_order_id="zoho_ord_201")
        active = adapter.fetch_status(provider_order_id="zoho_ord_202")

        self.assertEqual(
            paid,
            GatewayStatusResult(
                provider_order_id="zoho_ord_201",
                raw_status="PAID",
                is_paid=True,
                paid_amount_paise=24975,
                currency="INR",
            ),
        )
        self.assertEqual(
            active,
            GatewayStatusResult(
                provider_order_id="zoho_ord_202",
                raw_status="ACTIVE",
                is_paid=False,
                paid_amount_paise=None,
                currency="INR",
            ),
        )
        for call in mock_urlopen.call_args_list:
            self.assertEqual(call.kwargs["timeout"], 10)

    @patch.dict(os.environ, _ZOHO_ENV, clear=True)
    @patch("infrastructure.payments.gateways.urllib.request.urlopen")
    def test_initiate_refund_success(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _mock_json_response(
            {
                "code": 0,
                "message": "success",
                "refund": {
                    "refund_id": "173000002895561",
                    "status": "succeeded",
                },
            }
        )

        ref_id = ZohoPaymentsAdapter().initiate_refund(
            provider_order_id="zoho_ord_201",
            refund_id="ref_zoho_1",
            amount_paise=12500,
            reason="requested_by_customer",
        )

        self.assertEqual(ref_id, "173000002895561")
        req = mock_urlopen.call_args.args[0]
        self.assertEqual(mock_urlopen.call_args.kwargs["timeout"], 10)
        self.assertEqual(
            req.full_url,
            "https://payments.zoho.in/api/v1/payments/zoho_ord_201/refunds?account_id=acc_98765",
        )
        sent_body = json.loads(req.data.decode("utf-8"))
        self.assertEqual(sent_body["amount"], "125.00")
        self.assertEqual(sent_body["refund_id"], "ref_zoho_1")
        self.assertEqual(sent_body["reason"], "requested_by_customer")

    @patch.dict(os.environ, _ZOHO_ENV, clear=True)
    @patch("infrastructure.payments.gateways.urllib.request.urlopen")
    def test_timeout_and_502_raise_gateway_adapter_error(
        self, mock_urlopen: MagicMock
    ) -> None:
        mock_urlopen.side_effect = TimeoutError("read timed out")
        with self.assertRaises(GatewayAdapterError):
            ZohoPaymentsAdapter().fetch_status(provider_order_id="zoho_ord_201")

        mock_urlopen.side_effect = _http_error(
            url="https://payments.zoho.in/api/v1/paymentsessions",
            code=502,
            body="Bad Gateway",
        )
        with self.assertRaises(GatewayAdapterError) as ctx:
            ZohoPaymentsAdapter().initiate_refund(
                provider_order_id="zoho_ord_201",
                refund_id="ref_zoho_1",
                amount_paise=1000,
                reason="others",
            )
        self.assertEqual(ctx.exception.status_code, 502)

    @patch.dict(os.environ, _ZOHO_ENV, clear=True)
    @patch("infrastructure.payments.gateways.urllib.request.urlopen")
    def test_nonzero_zoho_code_raises_gateway_adapter_error(
        self, mock_urlopen: MagicMock
    ) -> None:
        mock_urlopen.return_value = _mock_json_response(
            {"code": 1001, "message": "Invalid account"}
        )
        with self.assertRaises(GatewayAdapterError):
            ZohoPaymentsAdapter().fetch_status(provider_order_id="zoho_ord_201")
