"""Unit and architectural boundary tests for BE1 Assignment 1 payment domain & ORM models."""

from __future__ import annotations

import ast
import inspect
import sys
import uuid
from dataclasses import FrozenInstanceError
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest import TestCase

from django.db import models

from domain.common.exceptions import ValidationDomainException
from domain.payments.entities import (
    HOLD_TTL_MINUTES,
    PaymentIntentEntity,
    PaymentProvider,
    PaymentStatus,
    calculate_gst_breakdown,
    compute_hold_expiry,
    round_half_up_ratio,
    rupees_to_paise_exact,
    validate_payment_status_transition,
    verify_request_hash,
)
from domain.payments.exceptions import (
    IdempotencyMismatchError,
    InvalidPaymentTransitionError,
)
from infrastructure.persistence import payment_models

FORBIDDEN_DOMAIN_ROOTS = {
    "django",
    "rest_framework",
    "requests",
    "supabase",
    "httpx",
    "aiohttp",
    "urllib3",
    "application",
    "infrastructure",
    "interface",
}


class PaymentDomainBoundaryTests(TestCase):
    """AST inspection tests ensuring domain/payments/ uses pure Python stdlib only."""

    def test_domain_payments_has_no_forbidden_or_third_party_imports(self) -> None:
        domain_payments_dir = Path(__file__).resolve().parent.parent / "domain" / "payments"
        py_files = sorted(domain_payments_dir.glob("*.py"))
        self.assertGreater(len(py_files), 0)

        for py_file in py_files:
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                imported_roots: list[str] = []
                if isinstance(node, ast.Import):
                    imported_roots = [alias.name.split(".")[0] for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                    imported_roots = [node.module.split(".")[0]]

                for root in imported_roots:
                    self.assertNotIn(
                        root,
                        FORBIDDEN_DOMAIN_ROOTS,
                        msg=f"Forbidden import '{root}' in {py_file}:{node.lineno}",
                    )
                    self.assertTrue(
                        root == "domain" or root in sys.stdlib_module_names,
                        msg=f"Non-stdlib import '{root}' in {py_file}:{node.lineno}",
                    )


class PaymentOrmModelsTests(TestCase):
    """ORM inspection tests ensuring all payment models are unmanaged."""

    def test_all_payment_models_are_unmanaged(self) -> None:
        discovered = [
            cls
            for _, cls in inspect.getmembers(payment_models, inspect.isclass)
            if issubclass(cls, models.Model) and cls.__module__ == payment_models.__name__
        ]
        self.assertEqual(
            {cls.__name__ for cls in discovered},
            {"PaymentIntentModel", "PaymentWebhookEventModel"},
        )
        for model_cls in discovered:
            self.assertFalse(
                model_cls._meta.managed,
                msg=f"{model_cls.__name__} must declare managed = False",
            )

    def test_payment_model_tables_and_constraints(self) -> None:
        self.assertEqual(payment_models.PaymentIntentModel._meta.db_table, "payment_intents")
        self.assertEqual(
            payment_models.PaymentIntentModel._meta.unique_together,
            (("user_id", "idempotency_key"),),
        )
        self.assertTrue(payment_models.PaymentIntentModel._meta.get_field("order_id").null)
        self.assertTrue(payment_models.PaymentIntentModel._meta.get_field("provider_order_id").unique)

        self.assertEqual(
            payment_models.PaymentWebhookEventModel._meta.db_table,
            "payment_webhook_events",
        )
        self.assertEqual(
            payment_models.PaymentWebhookEventModel._meta.unique_together,
            (("provider", "provider_event_id"),),
        )


class PaymentDomainLogicTests(TestCase):
    """Unit tests for payment domain rules, enums, and frozen entity."""

    def test_enums_and_hold_ttl_constants(self) -> None:
        self.assertEqual(HOLD_TTL_MINUTES, 5)
        self.assertEqual(
            [s.value for s in PaymentStatus],
            [
                "CREATED",
                "PENDING",
                "PAID",
                "FAILED",
                "EXPIRED",
                "REFUND_REQUIRED",
                "REFUNDED",
            ],
        )
        self.assertEqual(
            [p.value for p in PaymentProvider],
            ["ZOHO_PAY"],
        )

    def test_compute_hold_expiry_adds_five_minutes(self) -> None:
        created_at = datetime(2026, 12, 7, 10, 0, 0, tzinfo=UTC)
        expires_at = compute_hold_expiry(created_at)
        self.assertEqual(expires_at, created_at + timedelta(minutes=5))

    def test_verify_request_hash_matches_and_mismatches(self) -> None:
        digest = "a" * 64
        verify_request_hash(digest, digest)

        with self.assertRaises(IdempotencyMismatchError):
            verify_request_hash(digest, "b" * 64)

    def test_payment_intent_entity_is_frozen(self) -> None:
        now = datetime(2026, 12, 7, 10, 0, 0, tzinfo=UTC)
        entity = PaymentIntentEntity(
            id=uuid.uuid4(),
            tenant_id=uuid.uuid4(),
            canteen_id=uuid.uuid4(),
            user_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            request_hash="a" * 64,
            cart_snapshot=[{"menu_item_id": str(uuid.uuid4()), "quantity": 1}],
            pickup_slot=now + timedelta(minutes=30),
            subtotal_paise=5000,
            gst_rate_percent=Decimal("5.00"),
            gst_amount_paise=238,
            amount_paise=5000,
            is_tax_inclusive=True,
            currency="INR",
            provider=PaymentProvider.ZOHO_PAY,
            provider_order_id="zoho_order_123",
            payment_session_id="session_123",
            upi_uri="upi://pay?pa=test@upi",
            payment_url="https://payments.example.com/session_123",
            status=PaymentStatus.PENDING,
            order_id=None,
            expires_at=compute_hold_expiry(now),
            created_at=now,
        )
        with self.assertRaises(FrozenInstanceError):
            entity.status = PaymentStatus.PAID  # type: ignore[misc]

    def test_centralized_status_transitions_valid_and_invalid(self) -> None:
        self.assertEqual(
            validate_payment_status_transition(PaymentStatus.CREATED, PaymentStatus.PENDING),
            PaymentStatus.PENDING,
        )
        self.assertEqual(
            validate_payment_status_transition(PaymentStatus.PENDING, PaymentStatus.PAID),
            PaymentStatus.PAID,
        )
        self.assertEqual(
            validate_payment_status_transition(PaymentStatus.PENDING, PaymentStatus.FAILED),
            PaymentStatus.FAILED,
        )
        self.assertEqual(
            validate_payment_status_transition(PaymentStatus.PENDING, PaymentStatus.EXPIRED),
            PaymentStatus.EXPIRED,
        )
        self.assertEqual(
            validate_payment_status_transition(
                PaymentStatus.PENDING, PaymentStatus.REFUND_REQUIRED
            ),
            PaymentStatus.REFUND_REQUIRED,
        )
        self.assertEqual(
            validate_payment_status_transition(PaymentStatus.PAID, PaymentStatus.REFUNDED),
            PaymentStatus.REFUNDED,
        )
        self.assertEqual(
            validate_payment_status_transition(
                PaymentStatus.REFUND_REQUIRED, PaymentStatus.REFUNDED
            ),
            PaymentStatus.REFUNDED,
        )

        invalid_pairs = [
            (PaymentStatus.CREATED, PaymentStatus.PAID),
            (PaymentStatus.CREATED, PaymentStatus.REFUNDED),
            (PaymentStatus.PAID, PaymentStatus.FAILED),
            (PaymentStatus.PAID, PaymentStatus.EXPIRED),
            (PaymentStatus.REFUNDED, PaymentStatus.PAID),
            (PaymentStatus.EXPIRED, PaymentStatus.PAID),
            (PaymentStatus.FAILED, PaymentStatus.PAID),
            (PaymentStatus.PENDING, PaymentStatus.REFUNDED),
        ]
        for current, target in invalid_pairs:
            with self.assertRaises(InvalidPaymentTransitionError):
                validate_payment_status_transition(current, target)

    def test_integer_paise_gst_exclusive_and_inclusive_rates(self) -> None:
        # Exclusive ₹100 across 0%, 5%, 12%, 18%, 28%
        for rate, exp_gst, exp_total in (
            ("0.00", 0, 10000),
            ("5.00", 500, 10500),
            ("12.00", 1200, 11200),
            ("18.00", 1800, 11800),
            ("28.00", 2800, 12800),
        ):
            res = calculate_gst_breakdown(
                subtotal_paise=10000,
                gst_rate_percent=Decimal(rate),
                is_tax_inclusive=False,
            )
            self.assertEqual(res.gst_amount_paise, exp_gst)
            self.assertEqual(res.total_paise, exp_total)

        # Inclusive exact examples from PRD (GST NOT added again)
        for subtotal, rate, exp_gst in (
            (10000, "0.00", 0),
            (10500, "5.00", 500),
            (11200, "12.00", 1200),
            (11800, "18.00", 1800),
            (12800, "28.00", 2800),
        ):
            res = calculate_gst_breakdown(
                subtotal_paise=subtotal,
                gst_rate_percent=Decimal(rate),
                is_tax_inclusive=True,
            )
            self.assertEqual(res.gst_amount_paise, exp_gst)
            self.assertEqual(res.total_paise, subtotal)

        # Decimal GST rate (2.50% -> 250 bps)
        dec_res = calculate_gst_breakdown(
            subtotal_paise=2000,
            gst_rate_percent=Decimal("2.50"),
            is_tax_inclusive=False,
        )
        self.assertEqual(dec_res.gst_rate_bps, 250)
        self.assertEqual(dec_res.gst_amount_paise, 50)
        self.assertEqual(dec_res.total_paise, 2050)

    def test_gst_half_up_rounding_boundaries_and_validation(self) -> None:
        # Exclusive 5% (ratio 1/20): S=9 -> 0.45 -> 0; S=10 -> 0.50 -> 1; S=11 -> 0.55 -> 1
        self.assertEqual(
            calculate_gst_breakdown(
                subtotal_paise=9, gst_rate_percent="5.00", is_tax_inclusive=False
            ).gst_amount_paise,
            0,
        )
        self.assertEqual(
            calculate_gst_breakdown(
                subtotal_paise=10, gst_rate_percent="5.00", is_tax_inclusive=False
            ).gst_amount_paise,
            1,
        )
        self.assertEqual(
            calculate_gst_breakdown(
                subtotal_paise=11, gst_rate_percent="5.00", is_tax_inclusive=False
            ).gst_amount_paise,
            1,
        )

        # Inclusive 20% (2000/12000 = 1/6): S=2 -> 0.333 -> 0; S=3 -> 0.5 -> 1; S=4 -> 0.667 -> 1
        self.assertEqual(
            calculate_gst_breakdown(
                subtotal_paise=2, gst_rate_percent="20.00", is_tax_inclusive=True
            ).gst_amount_paise,
            0,
        )
        self.assertEqual(
            calculate_gst_breakdown(
                subtotal_paise=3, gst_rate_percent="20.00", is_tax_inclusive=True
            ).gst_amount_paise,
            1,
        )
        self.assertEqual(
            calculate_gst_breakdown(
                subtotal_paise=4, gst_rate_percent="20.00", is_tax_inclusive=True
            ).gst_amount_paise,
            1,
        )
        self.assertEqual(round_half_up_ratio(1, 2), 1)
        self.assertEqual(rupees_to_paise_exact(Decimal("49.50")), 4950)

        for bad_rate in ("-0.01", "28.01", "abc", "", 5.5, None, True):
            with self.assertRaises(ValidationDomainException):
                calculate_gst_breakdown(
                    subtotal_paise=1000,
                    gst_rate_percent=bad_rate,  # type: ignore[arg-type]
                    is_tax_inclusive=True,
                )
        for bad_subtotal in (0, -100):
            with self.assertRaises(ValidationDomainException):
                calculate_gst_breakdown(
                    subtotal_paise=bad_subtotal,
                    gst_rate_percent="5.00",
                    is_tax_inclusive=True,
                )
