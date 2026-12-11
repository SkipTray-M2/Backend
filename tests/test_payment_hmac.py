"""Unit and security tests for pure-Python Zoho webhook HMAC verifier."""

import ast
import hashlib
import hmac
from pathlib import Path
import time
import unittest
from unittest.mock import patch

from domain.payments.webhook_security import (
    DEFAULT_MAX_AGE_MS,
    DEFAULT_MAX_FUTURE_SKEW_MS,
    verify_zoho_signature,
)


def _zoho_header(raw_body: bytes, timestamp: str, secret: str, *, uppercase: bool = False) -> str:
    payload = f"{timestamp}.".encode() + raw_body
    hex_sig = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    if uppercase:
        hex_sig = hex_sig.upper()
    return f"t={timestamp},v={hex_sig}"


class ZohoWebhookHMACTests(unittest.TestCase):
    def setUp(self):
        self.raw_body = b'{"event_type":"payment_succeeded","payment_id":"zp_999","amount":25000}'
        self.now_ms = time.time_ns() // 1_000_000
        self.timestamp = str(self.now_ms)
        self.secret = "zoho_test_secret_key_002"
        self.valid_header = _zoho_header(self.raw_body, self.timestamp, self.secret)

    def test_default_timestamp_windows_are_300000ms_in_both_directions(self):
        self.assertEqual(DEFAULT_MAX_AGE_MS, 300_000)
        self.assertEqual(DEFAULT_MAX_FUTURE_SKEW_MS, 300_000)

    def test_valid_signature_returns_true(self):
        self.assertTrue(
            verify_zoho_signature(self.raw_body, self.valid_header, self.secret, now_ms=self.now_ms)
        )

    def test_incorrect_signature_returns_false(self):
        bad_header = f"t={self.timestamp},v={'0' * 64}"
        self.assertFalse(
            verify_zoho_signature(self.raw_body, bad_header, self.secret, now_ms=self.now_ms)
        )

    def test_incorrect_secret_returns_false(self):
        self.assertFalse(
            verify_zoho_signature(self.raw_body, self.valid_header, "wrong-secret", now_ms=self.now_ms)
        )

    def test_one_byte_modified_body_returns_false(self):
        tampered = self.raw_body[:-1] + b"X"
        self.assertFalse(
            verify_zoho_signature(tampered, self.valid_header, self.secret, now_ms=self.now_ms)
        )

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

    def test_invalid_signature_length_returns_false(self):
        short_hex = f"t={self.timestamp},v={'a' * 63}"
        long_hex = f"t={self.timestamp},v={'a' * 65}"
        self.assertFalse(verify_zoho_signature(self.raw_body, short_hex, self.secret))
        self.assertFalse(verify_zoho_signature(self.raw_body, long_hex, self.secret))

    def test_invalid_hexadecimal_signature_returns_false(self):
        non_hex = f"t={self.timestamp},v={'z' * 64}"
        self.assertFalse(verify_zoho_signature(self.raw_body, non_hex, self.secret))

    def test_uppercase_hexadecimal_signature_accepted(self):
        upper_header = _zoho_header(self.raw_body, self.timestamp, self.secret, uppercase=True)
        self.assertTrue(
            verify_zoho_signature(self.raw_body, upper_header, self.secret, now_ms=self.now_ms)
        )

    def test_timestamp_within_age_and_future_skew_accepted(self):
        fixed_now_ms = 1_733_550_123_000
        with patch("domain.payments.webhook_security.time.time_ns", return_value=fixed_now_ms * 1_000_000):
            for offset_ms in (-300_000, -150_000, 0, 30_000, 300_000):
                ts = str(fixed_now_ms + offset_ms)
                header = _zoho_header(self.raw_body, ts, self.secret)
                self.assertTrue(
                    verify_zoho_signature(self.raw_body, header, self.secret),
                    f"Expected offset {offset_ms}ms to be accepted",
                )

    def test_stale_and_excessively_future_timestamps_rejected_even_with_valid_hmac(self):
        fixed_now_ms = 1_733_550_123_000
        with patch("domain.payments.webhook_security.time.time_ns", return_value=fixed_now_ms * 1_000_000):
            for offset_ms in (-300_001, -3_600_000, 300_001, 3_600_000):
                ts = str(fixed_now_ms + offset_ms)
                header = _zoho_header(self.raw_body, ts, self.secret)
                self.assertFalse(
                    verify_zoho_signature(self.raw_body, header, self.secret),
                    f"Expected offset {offset_ms}ms to be rejected",
                )

    def test_seconds_timestamp_rejected_as_stale_against_millisecond_clock(self):
        fixed_now_ms = 1_733_550_123_000
        seconds_ts = str(fixed_now_ms // 1000)
        header = _zoho_header(self.raw_body, seconds_ts, self.secret)
        self.assertFalse(
            verify_zoho_signature(self.raw_body, header, self.secret, now_ms=fixed_now_ms)
        )

    def test_non_integer_zero_or_malformed_timestamps_rejected_even_with_valid_hmac(self):
        fixed_now_ms = 1_733_550_123_000
        malformed_timestamps = [
            "0",
            "not-a-number",
            "-1733550123000",
            "+1733550123000",
            "1733550123000.5",
            "1733_550_123_000",
            "nan",
            "inf",
        ]
        with patch("domain.payments.webhook_security.time.time_ns", return_value=fixed_now_ms * 1_000_000):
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
                max_age_ms=-1,
                now_ms=self.now_ms,
            )
        )
        self.assertFalse(
            verify_zoho_signature(
                self.raw_body,
                self.valid_header,
                self.secret,
                max_future_skew_ms=-1,
                now_ms=self.now_ms,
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
        allowed = {"hmac", "hashlib", "time"}
        imported: set[str] = set()
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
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

    def test_verifier_uses_hmac_compare_digest(self):
        func_nodes = {
            node.name: node
            for node in self.tree.body
            if isinstance(node, ast.FunctionDef)
        }
        self.assertEqual(set(func_nodes.keys()), {"verify_zoho_signature"})
        calls_compare_digest = any(
            isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute)
            and isinstance(n.func.value, ast.Name)
            and n.func.value.id == "hmac"
            and n.func.attr == "compare_digest"
            for n in ast.walk(func_nodes["verify_zoho_signature"])
        )
        self.assertTrue(calls_compare_digest, "verify_zoho_signature must call hmac.compare_digest")
