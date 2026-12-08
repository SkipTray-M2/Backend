"""Unit tests for payment gateway ports and Cashfree/Zoho adapters."""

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
from infrastructure.payments.gateways import (
    CashfreeGatewayAdapter,
    ZohoPaymentsAdapter,
)

_CASHFREE_ENV = {
    "CASHFREE_APP_ID": "test-cf-app-id",
    "CASHFREE_SECRET_KEY": "test-cf-secret-key",
    "CASHFREE_ENV": "SANDBOX",
}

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
        self.assertIsInstance(CashfreeGatewayAdapter(), PaymentGatewayPort)
        self.assertIsInstance(ZohoPaymentsAdapter(), PaymentGatewayPort)


class CashfreeGatewayAdapterTests(unittest.TestCase):
    """Mocked unit tests for CashfreeGatewayAdapter."""

    @patch.dict(os.environ, _CASHFREE_ENV, clear=True)
    @patch("infrastructure.payments.gateways.urllib.request.urlopen")
    def test_create_session_success_sandbox(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _mock_json_response(
            {
                "order_id": "pg_ord_101",
                "payment_session_id": "session_cf_abc",
                "upi_uri": "upi://pay?pa=merchant@cashfree&tr=pg_ord_101",
                "payments": {"url": "https://sandbox.cashfree.com/pg/pay/session_cf_abc"},
            }
        )

        adapter = CashfreeGatewayAdapter()
        result = adapter.create_session(
            provider_order_id="pg_ord_101",
            amount_paise=15050,
            currency="INR",
            customer_id="usr_42",
            customer_phone="9876543210",
        )

        self.assertEqual(
            result,
            GatewaySessionResult(
                provider_order_id="pg_ord_101",
                payment_session_id="session_cf_abc",
                upi_uri="upi://pay?pa=merchant@cashfree&tr=pg_ord_101",
                payment_url="https://sandbox.cashfree.com/pg/pay/session_cf_abc",
            ),
        )

        req = mock_urlopen.call_args.args[0]
        self.assertEqual(mock_urlopen.call_args.kwargs["timeout"], 10)
        self.assertEqual(req.full_url, "https://sandbox.cashfree.com/pg/orders")
        self.assertEqual(req.get_method(), "POST")
        headers = {k.lower(): v for k, v in req.header_items()}
        self.assertEqual(headers["x-api-version"], "2023-08-01")
        self.assertEqual(headers["x-client-id"], "test-cf-app-id")
        self.assertEqual(headers["x-client-secret"], "test-cf-secret-key")
        sent_body = json.loads(req.data.decode("utf-8"))
        self.assertEqual(sent_body["order_id"], "pg_ord_101")
        self.assertEqual(sent_body["order_amount"], 150.5)
        self.assertEqual(sent_body["order_currency"], "INR")
        self.assertEqual(
            sent_body["customer_details"],
            {"customer_id": "usr_42", "customer_phone": "9876543210"},
        )

    @patch.dict(
        os.environ,
        {**_CASHFREE_ENV, "CASHFREE_ENV": "PROD"},
        clear=True,
    )
    @patch("infrastructure.payments.gateways.urllib.request.urlopen")
    def test_create_session_uses_prod_url(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _mock_json_response(
            {
                "order_id": "pg_ord_prod",
                "payment_session_id": "session_prod",
                "payment_url": "https://api.cashfree.com/pg/pay/session_prod",
            }
        )

        CashfreeGatewayAdapter().create_session(
            provider_order_id="pg_ord_prod",
            amount_paise=10000,
            currency="INR",
            customer_id="usr_1",
            customer_phone="9999999999",
        )

        req = mock_urlopen.call_args.args[0]
        self.assertEqual(req.full_url, "https://api.cashfree.com/pg/orders")
        self.assertEqual(mock_urlopen.call_args.kwargs["timeout"], 10)

    @patch.dict(os.environ, _CASHFREE_ENV, clear=True)
    @patch("infrastructure.payments.gateways.urllib.request.urlopen")
    def test_fetch_status_paid_vs_active(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.side_effect = [
            _mock_json_response(
                {
                    "order_id": "pg_ord_101",
                    "order_status": "PAID",
                    "order_amount": 150.5,
                    "order_currency": "INR",
                }
            ),
            _mock_json_response(
                {
                    "order_id": "pg_ord_102",
                    "order_status": "ACTIVE",
                    "order_amount": 150.5,
                    "order_currency": "INR",
                }
            ),
        ]

        adapter = CashfreeGatewayAdapter()
        paid = adapter.fetch_status(provider_order_id="pg_ord_101")
        active = adapter.fetch_status(provider_order_id="pg_ord_102")

        self.assertEqual(
            paid,
            GatewayStatusResult(
                provider_order_id="pg_ord_101",
                raw_status="PAID",
                is_paid=True,
                paid_amount_paise=15050,
                currency="INR",
            ),
        )
        self.assertEqual(
            active,
            GatewayStatusResult(
                provider_order_id="pg_ord_102",
                raw_status="ACTIVE",
                is_paid=False,
                paid_amount_paise=None,
                currency="INR",
            ),
        )
        for call in mock_urlopen.call_args_list:
            self.assertEqual(call.kwargs["timeout"], 10)

    @patch.dict(os.environ, _CASHFREE_ENV, clear=True)
    @patch("infrastructure.payments.gateways.urllib.request.urlopen")
    def test_initiate_refund_success(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _mock_json_response(
            {
                "cf_refund_id": "41805719",
                "refund_id": "ref_001",
                "refund_status": "PENDING",
            }
        )

        ref_id = CashfreeGatewayAdapter().initiate_refund(
            provider_order_id="pg_ord_101",
            refund_id="ref_001",
            amount_paise=5025,
            reason="Slot hold expired",
        )

        self.assertEqual(ref_id, "41805719")
        req = mock_urlopen.call_args.args[0]
        self.assertEqual(mock_urlopen.call_args.kwargs["timeout"], 10)
        self.assertEqual(req.full_url, "https://sandbox.cashfree.com/pg/orders/pg_ord_101/refunds")
        self.assertEqual(req.get_method(), "POST")
        sent_body = json.loads(req.data.decode("utf-8"))
        self.assertEqual(
            sent_body,
            {
                "refund_amount": 50.25,
                "refund_id": "ref_001",
                "refund_note": "Slot hold expired",
            },
        )

    @patch.dict(os.environ, _CASHFREE_ENV, clear=True)
    @patch("infrastructure.payments.gateways.urllib.request.urlopen")
    def test_timeout_raises_gateway_adapter_error(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.side_effect = TimeoutError("timed out")

        with self.assertRaises(GatewayAdapterError):
            CashfreeGatewayAdapter().fetch_status(provider_order_id="pg_ord_101")

    @patch.dict(os.environ, _CASHFREE_ENV, clear=True)
    @patch("infrastructure.payments.gateways.urllib.request.urlopen")
    def test_http_502_raises_gateway_adapter_error(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.side_effect = _http_error(
            url="https://sandbox.cashfree.com/pg/orders",
            code=502,
            body='{"message":"Bad Gateway"}',
        )

        with self.assertRaises(GatewayAdapterError) as ctx:
            CashfreeGatewayAdapter().create_session(
                provider_order_id="pg_ord_101",
                amount_paise=10000,
                currency="INR",
                customer_id="usr_1",
                customer_phone="9999999999",
            )
        self.assertEqual(ctx.exception.status_code, 502)

    @patch.dict(os.environ, {}, clear=True)
    def test_missing_env_raises_gateway_adapter_error(self) -> None:
        with self.assertRaises(GatewayAdapterError):
            CashfreeGatewayAdapter().fetch_status(provider_order_id="pg_ord_101")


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
