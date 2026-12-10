"""Unit tests for payment gateway ports and Zoho Payments adapter."""

from __future__ import annotations

import ast
import importlib
import io
import json
import os
import unittest
import urllib.error
import urllib.parse
from pathlib import Path
from unittest.mock import MagicMock, patch

from application.payments.ports import (
    GatewayAdapterError,
    GatewaySessionResult,
    GatewayStatusResult,
    PaymentGatewayPort,
)
from domain.payments.webhook_security import verify_zoho_signature
from infrastructure.payments.gateways import (
    DEFAULT_ZOHO_OAUTH_TOKEN_URL,
    DEFAULT_ZOHO_PAY_BASE_URL,
    ZohoPaymentsAdapter,
    _compute_effective_cache_ttl,
    clear_zoho_token_cache,
)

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


_ZOHO_OAUTH_ENV = {
    "ZOHO_PAY_CLIENT_ID": "zoho_client_123",
    "ZOHO_PAY_CLIENT_SECRET": "super_secret_client_value_xyz",
    "ZOHO_PAY_REFRESH_TOKEN": "super_secret_refresh_token_abc",
    "ZOHO_PAY_ACCOUNT_ID": "org_acc_in_1",
    "ZOHO_PAY_BASE_URL": "https://payments.zoho.in/api/v1",
    "ZOHO_PAY_WEBHOOK_SECRET": "wh_secret_in_999",
}


class ZohoOAuthAndCachingTests(unittest.TestCase):
    """Tests for 6B-01 settings, Zoho India OAuth refresh exchange, and org-scoped caching."""

    def setUp(self) -> None:
        clear_zoho_token_cache()

    def tearDown(self) -> None:
        clear_zoho_token_cache()

    def test_settings_load_zoho_and_hold_ttl_defaults(self) -> None:
        import config.settings as project_settings

        env_subset = {
            "DEBUG": "True",
            "ZOHO_PAY_CLIENT_ID": "cid_env",
            "ZOHO_PAY_CLIENT_SECRET": "csec_env",
            "ZOHO_PAY_REFRESH_TOKEN": "rtok_env",
            "ZOHO_PAY_ACCOUNT_ID": "acc_env",
            "ZOHO_PAY_WEBHOOK_SECRET": "wh_env",
        }
        try:
            with patch.dict(os.environ, env_subset, clear=True):
                reloaded = importlib.reload(project_settings)
                self.assertEqual(reloaded.ZOHO_PAY_CLIENT_ID, "cid_env")
                self.assertEqual(reloaded.ZOHO_PAY_CLIENT_SECRET, "csec_env")
                self.assertEqual(reloaded.ZOHO_PAY_REFRESH_TOKEN, "rtok_env")
                self.assertEqual(reloaded.ZOHO_PAY_ACCOUNT_ID, "acc_env")
                self.assertEqual(reloaded.ZOHO_PAY_WEBHOOK_SECRET, "wh_env")
                self.assertEqual(reloaded.ZOHO_PAY_BASE_URL, "https://payments.zoho.in/api/v1")
                self.assertEqual(reloaded.PAYMENT_HOLD_TTL_SECONDS, 300)
        finally:
            importlib.reload(project_settings)

    @patch.dict(os.environ, _ZOHO_OAUTH_ENV, clear=True)
    @patch("infrastructure.payments.gateways.urllib.request.urlopen")
    def test_oauth_refresh_exchange_uses_india_region_and_soid(
        self, mock_urlopen: MagicMock
    ) -> None:
        mock_urlopen.side_effect = [
            _mock_json_response(
                {
                    "access_token": "fresh_oauth_token_1",
                    "expires_in": 3600,
                    "token_type": "Bearer",
                }
            ),
            _mock_json_response(
                {
                    "code": 0,
                    "payments_session": {
                        "reference_id": "pi_oauth_1",
                        "status": "PAID",
                        "amount": "150.00",
                        "currency": "INR",
                        "payment_id": "zp_tx_oauth_1",
                    },
                }
            ),
        ]

        res = ZohoPaymentsAdapter().fetch_status(provider_order_id="pi_oauth_1")
        self.assertTrue(res.is_paid)
        self.assertEqual(res.paid_amount_paise, 15000)
        self.assertEqual(res.transaction_reference_number, "zp_tx_oauth_1")

        self.assertEqual(mock_urlopen.call_count, 2)
        oauth_req = mock_urlopen.call_args_list[0].args[0]
        api_req = mock_urlopen.call_args_list[1].args[0]

        self.assertEqual(oauth_req.full_url, DEFAULT_ZOHO_OAUTH_TOKEN_URL)
        self.assertEqual(oauth_req.get_method(), "POST")
        form_params = urllib.parse.parse_qs(oauth_req.data.decode("utf-8"))
        self.assertEqual(form_params["grant_type"], ["refresh_token"])
        self.assertEqual(form_params["client_id"], ["zoho_client_123"])
        self.assertEqual(form_params["client_secret"], ["super_secret_client_value_xyz"])
        self.assertEqual(form_params["refresh_token"], ["super_secret_refresh_token_abc"])
        self.assertEqual(form_params["soid"], ["zohopay.org_acc_in_1"])

        api_headers = {k.lower(): v for k, v in api_req.header_items()}
        self.assertEqual(api_headers["authorization"], "Zoho-oauthtoken fresh_oauth_token_1")
        self.assertTrue(api_req.full_url.startswith(DEFAULT_ZOHO_PAY_BASE_URL))

    @patch.dict(os.environ, _ZOHO_OAUTH_ENV, clear=True)
    @patch("infrastructure.payments.gateways.urllib.request.urlopen")
    def test_valid_token_cached_and_reused_across_calls(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.side_effect = [
            _mock_json_response({"access_token": "cached_tok_1", "expires_in": 3600}),
            _mock_json_response(
                {"code": 0, "payments_session": {"reference_id": "pi_1", "status": "ACTIVE"}}
            ),
            _mock_json_response(
                {"code": 0, "payments_session": {"reference_id": "pi_2", "status": "ACTIVE"}}
            ),
        ]

        ZohoPaymentsAdapter().fetch_status(provider_order_id="pi_1")
        ZohoPaymentsAdapter().fetch_status(provider_order_id="pi_2")

        # 1 OAuth exchange + 2 status GET calls = 3 total HTTP calls
        self.assertEqual(mock_urlopen.call_count, 3)
        oauth_calls = [
            c.args[0]
            for c in mock_urlopen.call_args_list
            if c.args[0].full_url == DEFAULT_ZOHO_OAUTH_TOKEN_URL
        ]
        self.assertEqual(len(oauth_calls), 1)
        api_headers_2 = {
            k.lower(): v for k, v in mock_urlopen.call_args_list[2].args[0].header_items()
        }
        self.assertEqual(api_headers_2["authorization"], "Zoho-oauthtoken cached_tok_1")

    @patch.dict(os.environ, _ZOHO_OAUTH_ENV, clear=True)
    @patch("infrastructure.payments.gateways.time.time")
    @patch("infrastructure.payments.gateways.time.monotonic")
    @patch("infrastructure.payments.gateways.urllib.request.urlopen")
    def test_approaching_expiry_triggers_token_refresh(
        self,
        mock_urlopen: MagicMock,
        mock_monotonic: MagicMock,
        mock_time: MagicMock,
    ) -> None:
        # expires_in=300 -> safety margin 60 -> refresh at +240s
        mock_monotonic.return_value = 1000.0
        mock_time.return_value = 1_700_000_000.0
        mock_urlopen.side_effect = [
            _mock_json_response({"access_token": "tok_v1", "expires_in": 300}),
            _mock_json_response(
                {"code": 0, "payments_session": {"reference_id": "pi_1", "status": "ACTIVE"}}
            ),
            _mock_json_response(
                {"code": 0, "payments_session": {"reference_id": "pi_2", "status": "ACTIVE"}}
            ),
            _mock_json_response({"access_token": "tok_v2", "expires_in": 300}),
            _mock_json_response(
                {"code": 0, "payments_session": {"reference_id": "pi_3", "status": "ACTIVE"}}
            ),
        ]

        adapter = ZohoPaymentsAdapter()
        adapter.fetch_status(provider_order_id="pi_1")

        # Still inside safe lifetime (1000 + 200 < 1240) -> reuses tok_v1
        mock_monotonic.return_value = 1200.0
        mock_time.return_value = 1_700_000_200.0
        adapter.fetch_status(provider_order_id="pi_2")

        # Approaching expiry within 60s safety margin (1000 + 245 >= 1240) -> refreshes to tok_v2
        mock_monotonic.return_value = 1245.0
        mock_time.return_value = 1_700_000_245.0
        adapter.fetch_status(provider_order_id="pi_3")

        oauth_calls = [
            c.args[0]
            for c in mock_urlopen.call_args_list
            if c.args[0].full_url == DEFAULT_ZOHO_OAUTH_TOKEN_URL
        ]
        self.assertEqual(len(oauth_calls), 2)
        last_headers = {
            k.lower(): v for k, v in mock_urlopen.call_args_list[-1].args[0].header_items()
        }
        self.assertEqual(last_headers["authorization"], "Zoho-oauthtoken tok_v2")

    @patch.dict(os.environ, _ZOHO_OAUTH_ENV, clear=True)
    @patch("infrastructure.payments.gateways.urllib.request.urlopen")
    def test_multi_organization_token_cache_isolation(
        self, mock_urlopen: MagicMock
    ) -> None:
        mock_urlopen.side_effect = [
            _mock_json_response({"access_token": "org_a_secret_tok", "expires_in": 3600}),
            _mock_json_response(
                {"code": 0, "payments_session": {"reference_id": "pi_a1", "status": "ACTIVE"}}
            ),
            _mock_json_response({"access_token": "org_b_secret_tok", "expires_in": 3600}),
            _mock_json_response(
                {"code": 0, "payments_session": {"reference_id": "pi_b1", "status": "ACTIVE"}}
            ),
            _mock_json_response(
                {"code": 0, "payments_session": {"reference_id": "pi_a2", "status": "ACTIVE"}}
            ),
        ]

        adapter = ZohoPaymentsAdapter()
        adapter.fetch_status(provider_order_id="pi_a1", account_id="org_A")
        adapter.fetch_status(provider_order_id="pi_b1", account_id="org_B")
        adapter.fetch_status(provider_order_id="pi_a2", account_id="org_A")

        self.assertEqual(mock_urlopen.call_count, 5)
        org_a_headers_1 = {
            k.lower(): v for k, v in mock_urlopen.call_args_list[1].args[0].header_items()
        }
        org_b_headers = {
            k.lower(): v for k, v in mock_urlopen.call_args_list[3].args[0].header_items()
        }
        org_a_headers_2 = {
            k.lower(): v for k, v in mock_urlopen.call_args_list[4].args[0].header_items()
        }
        self.assertEqual(org_a_headers_1["authorization"], "Zoho-oauthtoken org_a_secret_tok")
        self.assertEqual(org_b_headers["authorization"], "Zoho-oauthtoken org_b_secret_tok")
        self.assertEqual(org_a_headers_2["authorization"], "Zoho-oauthtoken org_a_secret_tok")

    def test_defensive_ttl_clamping_and_invalid_expiry_handling(self) -> None:
        # Unreasonable large TTL clamped to max 3600 minus 60s margin = 3540s
        self.assertEqual(_compute_effective_cache_ttl(99999999), 3540)
        self.assertEqual(_compute_effective_cache_ttl(3600), 3540)
        # Missing or malformed expiry uses conservative fallback (300 - 60 = 240s)
        self.assertEqual(_compute_effective_cache_ttl(None), 240)
        self.assertEqual(_compute_effective_cache_ttl(""), 240)
        self.assertEqual(_compute_effective_cache_ttl("not-a-number"), 240)
        self.assertEqual(_compute_effective_cache_ttl(float("inf")), 240)
        self.assertEqual(_compute_effective_cache_ttl(True), 240)
        # Zero, negative, or <= safety margin values return 0 (do not cache)
        self.assertEqual(_compute_effective_cache_ttl(0), 0)
        self.assertEqual(_compute_effective_cache_ttl(-120), 0)
        self.assertEqual(_compute_effective_cache_ttl(60), 0)
        self.assertEqual(_compute_effective_cache_ttl(45), 0)

    @patch.dict(os.environ, _ZOHO_OAUTH_ENV, clear=True)
    @patch("infrastructure.payments.gateways.urllib.request.urlopen")
    def test_zero_or_negative_expiry_never_cached(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.side_effect = [
            _mock_json_response({"access_token": "ephemeral_tok_1", "expires_in": 0}),
            _mock_json_response(
                {"code": 0, "payments_session": {"reference_id": "pi_1", "status": "ACTIVE"}}
            ),
            _mock_json_response({"access_token": "ephemeral_tok_2", "expires_in": -50}),
            _mock_json_response(
                {"code": 0, "payments_session": {"reference_id": "pi_2", "status": "ACTIVE"}}
            ),
        ]

        adapter = ZohoPaymentsAdapter()
        adapter.fetch_status(provider_order_id="pi_1")
        adapter.fetch_status(provider_order_id="pi_2")

        # Both calls must exchange fresh tokens because zero/negative TTL tokens are never cached
        oauth_calls = [
            c.args[0]
            for c in mock_urlopen.call_args_list
            if c.args[0].full_url == DEFAULT_ZOHO_OAUTH_TOKEN_URL
        ]
        self.assertEqual(len(oauth_calls), 2)

    @patch.dict(os.environ, _ZOHO_OAUTH_ENV, clear=True)
    @patch("infrastructure.payments.gateways.urllib.request.urlopen")
    def test_oauth_errors_missing_token_and_no_secret_leakage(
        self, mock_urlopen: MagicMock
    ) -> None:
        # Missing access_token
        mock_urlopen.return_value = _mock_json_response({"expires_in": 3600})
        with self.assertRaises(GatewayAdapterError) as ctx1:
            ZohoPaymentsAdapter().fetch_status(provider_order_id="pi_err_1")
        self.assertNotIn("super_secret_client_value_xyz", str(ctx1.exception))
        self.assertNotIn("super_secret_refresh_token_abc", str(ctx1.exception))

        # HTTP 400 from OAuth endpoint containing secret echo in body must not leak
        mock_urlopen.side_effect = _http_error(
            url=DEFAULT_ZOHO_OAUTH_TOKEN_URL,
            code=400,
            body='{"error":"invalid_client","echo":"super_secret_client_value_xyz"}',
        )
        with self.assertRaises(GatewayAdapterError) as ctx2:
            ZohoPaymentsAdapter().fetch_status(provider_order_id="pi_err_2")
        self.assertEqual(ctx2.exception.status_code, 400)
        self.assertNotIn("super_secret_client_value_xyz", str(ctx2.exception))
        self.assertNotIn("super_secret_refresh_token_abc", str(ctx2.exception))

        # Invalid JSON from OAuth endpoint
        invalid_resp = MagicMock()
        invalid_resp.status = 200
        invalid_resp.getcode.return_value = 200
        invalid_resp.read.return_value = b"not-json"
        invalid_resp.__enter__.return_value = invalid_resp
        invalid_resp.__exit__.return_value = False
        mock_urlopen.side_effect = [invalid_resp]
        with self.assertRaises(GatewayAdapterError) as ctx3:
            ZohoPaymentsAdapter().fetch_status(provider_order_id="pi_err_3")
        self.assertNotIn("super_secret_client_value_xyz", str(ctx3.exception))

    @patch.dict(os.environ, _ZOHO_OAUTH_ENV, clear=True)
    @patch("infrastructure.payments.gateways.urllib.request.urlopen")
    def test_401_from_gateway_evicts_cached_token_and_retries_once(
        self, mock_urlopen: MagicMock
    ) -> None:
        mock_urlopen.side_effect = [
            _mock_json_response({"access_token": "stale_tok_1", "expires_in": 3600}),
            _http_error(
                url="https://payments.zoho.in/api/v1/paymentsessions/pi_401",
                code=401,
                body='{"code":57,"message":"Invalid OAuth token"}',
            ),
            _mock_json_response({"access_token": "fresh_tok_2", "expires_in": 3600}),
            _mock_json_response(
                {"code": 0, "payments_session": {"reference_id": "pi_401", "status": "ACTIVE"}}
            ),
        ]

        res = ZohoPaymentsAdapter().fetch_status(provider_order_id="pi_401")
        self.assertEqual(res.raw_status, "ACTIVE")
        self.assertEqual(mock_urlopen.call_count, 4)
        retry_headers = {
            k.lower(): v for k, v in mock_urlopen.call_args_list[-1].args[0].header_items()
        }
        self.assertEqual(retry_headers["authorization"], "Zoho-oauthtoken fresh_tok_2")

    @patch.dict(os.environ, _ZOHO_OAUTH_ENV, clear=True)
    @patch("infrastructure.payments.gateways.urllib.request.urlopen")
    def test_consecutive_401_from_gateway_fails_after_single_retry(
        self, mock_urlopen: MagicMock
    ) -> None:
        mock_urlopen.side_effect = [
            _mock_json_response({"access_token": "stale_tok_1", "expires_in": 3600}),
            _http_error(
                url="https://payments.zoho.in/api/v1/paymentsessions/pi_401_2",
                code=401,
                body='{"code":57,"message":"Invalid OAuth token"}',
            ),
            _mock_json_response({"access_token": "still_rejected_tok_2", "expires_in": 3600}),
            _http_error(
                url="https://payments.zoho.in/api/v1/paymentsessions/pi_401_2",
                code=401,
                body='{"code":57,"message":"Invalid OAuth token"}',
            ),
        ]

        with self.assertRaises(GatewayAdapterError) as ctx:
            ZohoPaymentsAdapter().fetch_status(provider_order_id="pi_401_2")
        self.assertEqual(ctx.exception.status_code, 401)
        self.assertEqual(mock_urlopen.call_count, 4)

    def test_webhook_secret_configuration_wired_into_signature_verifier(self) -> None:
        import hmac
        import hashlib
        import time

        body = b'{"event_type":"payment_succeeded","reference_id":"pi_1"}'
        secret = "zoho_configured_webhook_secret"
        ts = str(time.time_ns() // 1_000_000)
        digest = hmac.new(
            secret.encode("utf-8"),
            f"{ts}.".encode("utf-8") + body,
            hashlib.sha256,
        ).hexdigest()
        header = f"t={ts},v={digest}"
        self.assertTrue(verify_zoho_signature(body, header, secret))
        self.assertFalse(verify_zoho_signature(body, header, ""))
        self.assertFalse(verify_zoho_signature(body, header, "wrong_secret"))
