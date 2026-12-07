"""Unit and architectural boundary tests for BE1 Assignment 1 payment domain & ORM models."""

from __future__ import annotations

import ast
from dataclasses import FrozenInstanceError
from datetime import datetime, timedelta, timezone
import inspect
from pathlib import Path
import sys
from unittest import TestCase
import uuid

from django.db import models

from domain.payments.entities import (
    HOLD_TTL_MINUTES,
    PaymentIntentEntity,
    PaymentProvider,
    PaymentStatus,
    compute_hold_expiry,
    verify_request_hash,
)
from domain.payments.exceptions import IdempotencyMismatchError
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
            ["INITIATED", "CONFIRMED", "FAILED", "EXPIRED", "REFUND_REQUIRED"],
        )
        self.assertEqual(
            [p.value for p in PaymentProvider],
            ["CASHFREE", "ZOHO_PAY"],
        )

    def test_compute_hold_expiry_adds_five_minutes(self) -> None:
        created_at = datetime(2026, 12, 7, 10, 0, 0, tzinfo=timezone.utc)
        expires_at = compute_hold_expiry(created_at)
        self.assertEqual(expires_at, created_at + timedelta(minutes=5))

    def test_verify_request_hash_matches_and_mismatches(self) -> None:
        digest = "a" * 64
        verify_request_hash(digest, digest)

        with self.assertRaises(IdempotencyMismatchError):
            verify_request_hash(digest, "b" * 64)

    def test_payment_intent_entity_is_frozen(self) -> None:
        now = datetime(2026, 12, 7, 10, 0, 0, tzinfo=timezone.utc)
        entity = PaymentIntentEntity(
            id=uuid.uuid4(),
            tenant_id=uuid.uuid4(),
            canteen_id=uuid.uuid4(),
            user_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            request_hash="a" * 64,
            cart_snapshot=[{"menu_item_id": str(uuid.uuid4()), "quantity": 1}],
            pickup_slot=now + timedelta(minutes=30),
            amount_paise=5000,
            currency="INR",
            provider=PaymentProvider.CASHFREE,
            provider_order_id="cf_order_123",
            payment_session_id="session_123",
            upi_uri="upi://pay?pa=test@upi",
            payment_url="https://payments.example.com/session_123",
            status=PaymentStatus.INITIATED,
            order_id=None,
            expires_at=compute_hold_expiry(now),
            created_at=now,
        )
        with self.assertRaises(FrozenInstanceError):
            entity.status = PaymentStatus.CONFIRMED  # type: ignore[misc]
