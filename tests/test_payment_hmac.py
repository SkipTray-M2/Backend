"""Unit and security tests for pure-Python Cashfree & Zoho webhook HMAC verifiers."""

import ast
import base64
import hashlib
import hmac
from pathlib import Path
import time
import unittest
from unittest.mock import patch

from domain.payments.webhook_security import (
    DEFAULT_TIMESTAMP_TOLERANCE_SECONDS,
    verify_cashfree_signature,
    verify_zoho_signature,
)


def _cashfree_sig(raw_body: bytes, timestamp: str, secret: str) -> str:
    payload = timestamp.encode("utf-8") + raw_body
    digest = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).digest()
    return base64.b64encode(digest).decode("ascii")


def _zoho_header(raw_body: bytes, timestamp: str, secret: str, *, uppercase: bool = False) -> str:
    payload = f"{timestamp}.".encode("utf-8") + raw_body
    hex_sig = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    if uppercase:
        hex_sig = hex_sig.upper()
    return f"t={timestamp},v={hex_sig}"


class CashfreeWebhookHMACTests(unittest.TestCase):
    def setUp(self):
        self.raw_body = b'{"event":"PAYMENT_SUCCESS_WEBHOOK","order_id":"ord_123","amount":120.00}'
        self.timestamp = "1733550000"
        self.secret = "cf_test_secret_key_001"
        self.valid_sig = _cashfree_sig(self.raw_body, self.timestamp, self.secret)

    def test_valid_signature_returns_true(self):
        self.assertTrue(
            verify_cashfree_signature(self.raw_body, self.timestamp, self.valid_sig, self.secret)
        )

    def test_incorrect_signature_returns_false(self):
        self.assertFalse(
            verify_cashfree_signature(self.raw_body, self.timestamp, "wrong-signature", self.secret)
        )

    def test_incorrect_secret_returns_false(self):
        self.assertFalse(
            verify_cashfree_signature(self.raw_body, self.timestamp, self.valid_sig, "wrong-secret")
        )

    def test_one_byte_modified_body_returns_false(self):
        tampered = self.raw_body[:-1] + b"!"
        self.assertFalse(
            verify_cashfree_signature(tampered, self.timestamp, self.valid_sig, self.secret)
        )

    def test_empty_raw_body_returns_false(self):
        self.assertFalse(verify_cashfree_signature(b"", self.timestamp, self.valid_sig, self.secret))

    def test_empty_timestamp_returns_false(self):
        self.assertFalse(verify_cashfree_signature(self.raw_body, "", self.valid_sig, self.secret))

    def test_empty_signature_returns_false(self):
        self.assertFalse(verify_cashfree_signature(self.raw_body, self.timestamp, "", self.secret))

    def test_empty_secret_returns_false(self):
        self.assertFalse(verify_cashfree_signature(self.raw_body, self.timestamp, self.valid_sig, ""))

    def test_signature_with_surrounding_whitespace_accepted(self):
        padded_sig = f"  {self.valid_sig}\n"
        self.assertTrue(
            verify_cashfree_signature(self.raw_body, self.timestamp, padded_sig, self.secret)
        )

    def test_invalid_input_types_fail_safely(self):
        invalid_cases = [
            (None, self.timestamp, self.valid_sig, self.secret),
            ("string-not-bytes", self.timestamp, self.valid_sig, self.secret),
            (self.raw_body, None, self.valid_sig, self.secret),
            (self.raw_body, 1733550000, self.valid_sig, self.secret),
            (self.raw_body, self.timestamp, None, self.secret),
            (self.raw_body, self.timestamp, b"bytes-sig", self.secret),
            (self.raw_body, self.timestamp, self.valid_sig, None),
        ]
        for body, ts, sig, sec in invalid_cases:
            self.assertFalse(verify_cashfree_signature(body, ts, sig, sec))


class ZohoWebhookHMACTests(unittest.TestCase):
    def setUp(self):
        self.raw_body = b'{"event_type":"payment_succeeded","payment_id":"zp_999","amount":25000}'
        self.now = int(time.time())
        self.timestamp = str(self.now)
        self.secret = "zoho_test_secret_key_002"
        self.valid_header = _zoho_header(self.raw_body, self.timestamp, self.secret)

    def test_default_tolerance_is_300_seconds(self):
        self.assertEqual(DEFAULT_TIMESTAMP_TOLERANCE_SECONDS, 300)

    def test_valid_signature_returns_true(self):
        self.assertTrue(verify_zoho_signature(self.raw_body, self.valid_header, self.secret))

    def test_incorrect_signature_returns_false(self):
        bad_header = f"t={self.timestamp},v={'0' * 64}"
        self.assertFalse(verify_zoho_signature(self.raw_body, bad_header, self.secret))

    def test_incorrect_secret_returns_false(self):
        self.assertFalse(verify_zoho_signature(self.raw_body, self.valid_header, "wrong-secret"))

    def test_one_byte_modified_body_returns_false(self):
        tampered = self.raw_body[:-1] + b"X"
        self.assertFalse(verify_zoho_signature(tampered, self.valid_header, self.secret))

    def test_empty_raw_body_returns_false(self):
        self.assertFalse(verify_zoho_signature(b"", self.valid_header, self.secret))

    def test_empty_header_returns_false(self):
        self.assertFalse(verify_zoho_signature(self.raw_body, "", self.secret))

    def test_empty_secret_returns_false(self):
        self.assertFalse(verify_zoho_signature(self.raw_body, self.valid_header, ""))

    def test_missing_timestamp_returns_false(self):
        hex_only = self.valid_header.split(",", 1)[1]
        self.assertFalse(verify_zoho_signature(self.raw_body, hex_only, self.secret))
        self.assertFalse(verify_zoho_signature(self.raw_body, f"t=,{hex_only}", self.secret))

    def test_missing_signature_returns_false(self):
        self.assertFalse(verify_zoho_signature(self.raw_body, f"t={self.timestamp}", self.secret))
        self.assertFalse(verify_zoho_signature(self.raw_body, f"t={self.timestamp},v=", self.secret))

    def test_malformed_header_returns_false(self):
        for malformed in ("garbage", "t=123;v=abc", "x=1,y=2", "t=1,t=2,v=3", "t=1,v=2,"):
            self.assertFalse(verify_zoho_signature(self.raw_body, malformed, self.secret))

    def test_invalid_hexadecimal_signature_returns_false(self):
        non_hex = f"t={self.timestamp},v={'z' * 64}"
        self.assertFalse(verify_zoho_signature(self.raw_body, non_hex, self.secret))

    def test_uppercase_hexadecimal_signature_accepted(self):
        upper_header = _zoho_header(self.raw_body, self.timestamp, self.secret, uppercase=True)
        self.assertTrue(verify_zoho_signature(self.raw_body, upper_header, self.secret))

    def test_timestamp_within_plus_minus_300s_accepted(self):
        fixed_now = 1733550123.0
        with patch("domain.payments.webhook_security.time.time", return_value=fixed_now):
            for offset in (-300, -150, 0, 150, 300):
                ts = str(int(fixed_now) + offset)
                header = _zoho_header(self.raw_body, ts, self.secret)
                self.assertTrue(
                    verify_zoho_signature(self.raw_body, header, self.secret),
                    f"Expected offset {offset}s to be accepted",
                )

    def test_timestamp_outside_plus_minus_300s_rejected_even_with_valid_hmac(self):
        fixed_now = 1733550123.0
        with patch("domain.payments.webhook_security.time.time", return_value=fixed_now):
            for offset in (-301, -3600, 301, 3600):
                ts = str(int(fixed_now) + offset)
                header = _zoho_header(self.raw_body, ts, self.secret)
                self.assertFalse(
                    verify_zoho_signature(self.raw_body, header, self.secret),
                    f"Expected offset {offset}s to be rejected",
                )

    def test_non_integer_or_malformed_timestamps_rejected_even_with_valid_hmac(self):
        fixed_now = 1733550123.0
        malformed_timestamps = [
            "not-a-number",
            "-1733550123",
            "+1733550123",
            "1733550123.5",
            "1733_550_123",
            "nan",
            "inf",
        ]
        with patch("domain.payments.webhook_security.time.time", return_value=fixed_now):
            for bad_ts in malformed_timestamps:
                header = _zoho_header(self.raw_body, bad_ts, self.secret)
                self.assertFalse(
                    verify_zoho_signature(self.raw_body, header, self.secret),
                    f"Expected malformed timestamp {bad_ts!r} to be rejected",
                )

    def test_negative_tolerance_rejected(self):
        self.assertFalse(
            verify_zoho_signature(
                self.raw_body,
                self.valid_header,
                self.secret,
                tolerance_seconds=-1,
                now=self.now,
            )
        )

    def test_invalid_input_types_fail_safely(self):
        invalid_cases = [
            (None, self.valid_header, self.secret),
            ("not-bytes", self.valid_header, self.secret),
            (self.raw_body, None, self.secret),
            (self.raw_body, 12345, self.secret),
            (self.raw_body, self.valid_header, None),
            (self.raw_body, self.valid_header, b"bytes-secret"),
        ]
        for body, header, sec in invalid_cases:
            self.assertFalse(verify_zoho_signature(body, header, sec))


class WebhookSecurityArchitectureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.module_path = (
            Path(__file__).resolve().parent.parent / "domain" / "payments" / "webhook_security.py"
        )
        cls.source = cls.module_path.read_text(encoding="utf-8")
        cls.tree = ast.parse(cls.source)

    def test_only_permitted_stdlib_imports_used(self):
        allowed = {"hmac", "hashlib", "base64", "time"}
        imported: set[str] = set()
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    imported.add(node.module.split(".")[0])
        self.assertTrue(imported.issubset(allowed), f"Disallowed imports found: {imported - allowed}")
        self.assertEqual(imported, allowed)

    def test_no_django_or_third_party_imports(self):
        forbidden = {"django", "rest_framework", "requests", "httpx", "razorpay", "psycopg"}
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotIn(alias.name.split(".")[0], forbidden)
            elif isinstance(node, ast.ImportFrom) and node.module:
                self.assertNotIn(node.module.split(".")[0], forbidden)

    def test_both_functions_use_hmac_compare_digest(self):
        func_nodes = {
            node.name: node
            for node in self.tree.body
            if isinstance(node, ast.FunctionDef)
        }
        for fn_name in ("verify_cashfree_signature", "verify_zoho_signature"):
            self.assertIn(fn_name, func_nodes)
            calls_compare_digest = any(
                isinstance(n, ast.Call)
                and isinstance(n.func, ast.Attribute)
                and isinstance(n.func.value, ast.Name)
                and n.func.value.id == "hmac"
                and n.func.attr == "compare_digest"
                for n in ast.walk(func_nodes[fn_name])
            )
            self.assertTrue(calls_compare_digest, f"{fn_name} must call hmac.compare_digest")
