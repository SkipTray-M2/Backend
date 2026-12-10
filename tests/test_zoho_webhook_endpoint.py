"""Unit and API integration tests for BE1 Task 3: Zoho Webhook Endpoint & Replay Deduplication."""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
import threading
import unittest
from unittest.mock import patch

from django.db import DatabaseError, IntegrityError, close_old_connections, connection
from django.test import TransactionTestCase, override_settings
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.test import APIClient, APITestCase

from application.payments.use_cases import (
    PaymentWebhookEventRepository,
    ProcessPaymentWebhookUseCase,
    VerifyZohoWebhookUseCase,
)
from infrastructure.payments.repositories import (
    DjangoPaymentIntentRepository,
    DjangoPaymentWebhookEventRepository,
)
from infrastructure.persistence.uow import DjangoUnitOfWork
from infrastructure.persistence.models import (
    PublicCanteen,
    PublicMenuItem,
    PublicOrder,
    PublicOrderItem,
    PublicProfile,
    PublicTenant,
)
from infrastructure.persistence.payment_models import (
    PaymentIntentModel,
    PaymentWebhookEventModel,
)
from interface.v1.payments.views import ZohoWebhookView
from interface.v1.tests import _build_ddl_statements
from tests.test_payment_intents_api import _build_payment_intents_ddl

_WEBHOOK_PATH = "/api/v1/payments/webhooks/zoho/"
_WEBHOOK_SECRET = "zoho_webhook_test_secret_6b05"
_FIXED_NOW_MS = 1_733_550_999_000
_FIXED_UTC = datetime.fromtimestamp(_FIXED_NOW_MS / 1000, tz=UTC)


def _sign_zoho(raw_body: bytes, timestamp_ms: int | str, secret: str = _WEBHOOK_SECRET) -> str:
    digest = hmac.new(
        secret.encode("utf-8"),
        f"{timestamp_ms}.".encode("utf-8") + raw_body,
        hashlib.sha256,
    ).hexdigest()
    return f"t={timestamp_ms},v={digest}"


class ZohoWebhookEndpointTests(APITestCase):
    """End-to-end API, security, and replay deduplication tests for ZohoWebhookView."""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        is_pg = connection.vendor == "postgresql"
        with connection.cursor() as cursor:
            for ddl in _build_ddl_statements(is_pg):
                cursor.execute(ddl)
            for ddl in _build_payment_intents_ddl(is_pg):
                cursor.execute(ddl)

    @classmethod
    def tearDownClass(cls) -> None:
        with connection.cursor() as cursor:
            for table in (
                "payment_webhook_events",
                "payment_intents",
                "orders",
                "menu_items",
                "canteens",
                "profiles",
                "tenants",
            ):
                cursor.execute(f"DROP TABLE IF EXISTS {table}")
        super().tearDownClass()

    def setUp(self) -> None:
        self.tenant = PublicTenant.objects.create(
            id=uuid.uuid4(),
            name="Zoho Webhook Test Univ",
            slug="zoho-wh-univ",
            is_active=True,
        )
        self.canteen = PublicCanteen.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            name="Main Canteen",
            is_active=True,
        )
        self.student = PublicProfile.objects.create(
            id=uuid.uuid4(),
            name="Student One",
            role="STUDENT",
            tenant_id=self.tenant.id,
        )
        self.menu_item = PublicMenuItem.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            name="Webhook Test Meal",
            price="75.00",
        )
        self.intent = PaymentIntentModel.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            user_id=self.student.id,
            idempotency_key=str(uuid.uuid4()),
            request_hash="a" * 64,
            cart_snapshot={
                "items": [
                    {
                        "menu_item_id": str(self.menu_item.id),
                        "quantity": 1,
                        "unit_price_paise": 7500,
                        "line_amount_paise": 7500,
                    }
                ],
                "slot_label": "12:30",
                "target_date": _FIXED_UTC.date().isoformat(),
            },
            pickup_slot=_FIXED_UTC + timedelta(minutes=30),
            subtotal_paise=7500,
            gst_amount_paise=0,
            amount_paise=7500,
            currency="INR",
            provider="ZOHO_PAY",
            provider_order_id="zoho_ord_6b05_001",
            payment_session_id="zoho_sess_001",
            upi_uri="upi://pay?pa=test@upi",
            payment_url="https://payments.zoho.in/pay/zoho_sess_001",
            status="PENDING",
            order_id=None,
            expires_at=_FIXED_UTC + timedelta(minutes=5),
            created_at=_FIXED_UTC,
        )

    def tearDown(self) -> None:
        PublicOrderItem.objects.all().delete()
        PublicOrder.objects.all().delete()
        PublicMenuItem.objects.all().delete()
        PaymentWebhookEventModel.objects.all().delete()
        PaymentIntentModel.objects.all().delete()
        PublicProfile.objects.all().delete()
        PublicCanteen.objects.all().delete()
        PublicTenant.objects.all().delete()

    def _valid_payload(self, *, event_id: object = 1987000003853347) -> bytes:
        return json.dumps(
            {
                "event_id": event_id,
                "event_type": "payment.succeeded",
                "event_object": {
                    "payments_session": {
                        "reference_id": self.intent.provider_order_id,
                        "status": "PAID",
                        "amount_paise": 7500,
                        "currency": "INR",
                    }
                },
            }
        ).encode("utf-8")

    def _post_raw(self, raw_body: bytes, sig_header: str | None = None):
        client = APIClient(enforce_csrf_checks=True)
        headers = {}
        if sig_header is not None:
            headers["HTTP_X_ZOHO_WEBHOOK_SIGNATURE"] = sig_header
        return client.post(
            _WEBHOOK_PATH,
            data=raw_body,
            content_type="application/json",
            **headers,
        )

    def test_view_uses_allow_any_no_auth_and_csrf_exempt(self) -> None:
        self.assertEqual(ZohoWebhookView.authentication_classes, ())
        self.assertEqual(ZohoWebhookView.permission_classes, (AllowAny,))
        raw_body = self._valid_payload()
        with (
            override_settings(PAYMENT_WEBHOOK_SECRET=_WEBHOOK_SECRET),
            patch(
                "domain.payments.webhook_security.time.time_ns",
                return_value=_FIXED_NOW_MS * 1_000_000,
            ),
        ):
            resp = self._post_raw(raw_body, _sign_zoho(raw_body, _FIXED_NOW_MS))
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["status"], "PAID")
        self.assertFalse(resp.data["duplicate"])

        stored = PaymentWebhookEventModel.objects.get(
            provider="ZOHO_PAY",
            provider_event_id="1987000003853347",
        )
        self.assertTrue(stored.signature_valid)
        self.assertIsNotNone(stored.processed_at)
        order = PublicOrder.objects.get(payment_intent_id=self.intent.id)
        self.assertEqual(order.payment_status, "PAID")
        self.assertEqual(PublicOrderItem.objects.filter(order_id=order.id).count(), 1)

    def test_missing_or_invalid_signatures_and_modified_body_return_401(self) -> None:
        raw_body = self._valid_payload()
        valid_sig = _sign_zoho(raw_body, _FIXED_NOW_MS)
        with (
            override_settings(PAYMENT_WEBHOOK_SECRET=_WEBHOOK_SECRET),
            patch(
                "domain.payments.webhook_security.time.time_ns",
                return_value=_FIXED_NOW_MS * 1_000_000,
            ),
        ):
            r_missing = self._post_raw(raw_body, None)
            r_bad_sig = self._post_raw(raw_body, f"t={_FIXED_NOW_MS},v={'0' * 64}")
            r_tampered = self._post_raw(raw_body + b" ", valid_sig)

        for resp in (r_missing, r_bad_sig, r_tampered):
            self.assertEqual(resp.status_code, status.HTTP_401_UNAUTHORIZED)
            self.assertEqual(resp.data["code"], "INVALID_WEBHOOK_SIGNATURE")
        self.assertEqual(PaymentWebhookEventModel.objects.count(), 0)

    def test_expired_and_excessively_future_timestamps_return_401(self) -> None:
        raw_body = self._valid_payload()
        with (
            override_settings(PAYMENT_WEBHOOK_SECRET=_WEBHOOK_SECRET),
            patch(
                "domain.payments.webhook_security.time.time_ns",
                return_value=_FIXED_NOW_MS * 1_000_000,
            ),
        ):
            r_stale = self._post_raw(raw_body, _sign_zoho(raw_body, _FIXED_NOW_MS - 300_001))
            r_future = self._post_raw(raw_body, _sign_zoho(raw_body, _FIXED_NOW_MS + 300_001))

        self.assertEqual(r_stale.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(r_future.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(PaymentWebhookEventModel.objects.count(), 0)

    def test_missing_webhook_secret_fails_closed(self) -> None:
        raw_body = self._valid_payload()
        with (
            override_settings(PAYMENT_WEBHOOK_SECRET=""),
            patch(
                "domain.payments.webhook_security.time.time_ns",
                return_value=_FIXED_NOW_MS * 1_000_000,
            ),
        ):
            resp = self._post_raw(raw_body, _sign_zoho(raw_body, _FIXED_NOW_MS, "any_secret"))

        self.assertEqual(resp.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(PaymentWebhookEventModel.objects.count(), 0)

    def test_invalid_event_ids_and_malformed_json_return_400(self) -> None:
        bad_bodies = [
            b"{not-valid-json",
            b"[]",
            self._valid_payload(event_id=True),
            self._valid_payload(event_id=False),
            self._valid_payload(event_id=None),
            self._valid_payload(event_id=""),
            self._valid_payload(event_id="   "),
            json.dumps({"event_id": "evt_1", "event_type": ""}).encode("utf-8"),
        ]
        with (
            override_settings(PAYMENT_WEBHOOK_SECRET=_WEBHOOK_SECRET),
            patch(
                "domain.payments.webhook_security.time.time_ns",
                return_value=_FIXED_NOW_MS * 1_000_000,
            ),
        ):
            for body in bad_bodies:
                resp = self._post_raw(body, _sign_zoho(body, _FIXED_NOW_MS))
                self.assertEqual(
                    resp.status_code,
                    status.HTTP_400_BAD_REQUEST,
                    msg=f"Expected 400 for body={body!r}, got {resp.status_code}",
                )
                self.assertEqual(resp.data["code"], "INVALID_WEBHOOK_PAYLOAD")
        self.assertEqual(PaymentWebhookEventModel.objects.count(), 0)

    def test_duplicate_event_returns_200_without_reconciling_twice(self) -> None:
        raw_body = self._valid_payload(event_id="evt_replay_1")
        sig = _sign_zoho(raw_body, _FIXED_NOW_MS)
        with (
            override_settings(PAYMENT_WEBHOOK_SECRET=_WEBHOOK_SECRET),
            patch(
                "domain.payments.webhook_security.time.time_ns",
                return_value=_FIXED_NOW_MS * 1_000_000,
            ),
        ):
            first = self._post_raw(raw_body, sig)
            self.assertEqual(first.status_code, status.HTTP_200_OK)
            self.assertFalse(first.data["duplicate"])

            with patch(
                "application.payments.use_cases.ProcessPaymentWebhookUseCase.reconcile_verified_event"
            ) as mock_reconcile:
                second = self._post_raw(raw_body, sig)
                mock_reconcile.assert_not_called()

        self.assertEqual(second.status_code, status.HTTP_200_OK)
        self.assertEqual(second.data["status"], "duplicate")
        self.assertTrue(second.data["duplicate"])
        self.assertEqual(PaymentWebhookEventModel.objects.count(), 1)
        self.assertEqual(PublicOrder.objects.filter(payment_intent_id=self.intent.id).count(), 1)

    def test_concurrent_duplicate_insert_returns_200_without_500(self) -> None:
        raw_body = self._valid_payload(event_id="evt_concurrent_1")
        sig = _sign_zoho(raw_body, _FIXED_NOW_MS)
        PaymentWebhookEventModel.objects.create(
            provider="ZOHO_PAY",
            provider_event_id="evt_concurrent_1",
            provider_order_id=self.intent.provider_order_id,
            event_type="payment.succeeded",
            raw_payload=json.loads(raw_body.decode("utf-8")),
            signature_valid=True,
            processed_at=_FIXED_UTC,
        )
        with (
            override_settings(PAYMENT_WEBHOOK_SECRET=_WEBHOOK_SECRET),
            patch(
                "domain.payments.webhook_security.time.time_ns",
                return_value=_FIXED_NOW_MS * 1_000_000,
            ),
            patch(
                "infrastructure.payments.repositories.PaymentWebhookEventModel.objects.create",
                side_effect=IntegrityError("duplicate key value violates unique constraint"),
            ),
            patch(
                "application.payments.use_cases.ProcessPaymentWebhookUseCase.reconcile_verified_event"
            ) as mock_reconcile,
        ):
            resp = self._post_raw(raw_body, sig)
            mock_reconcile.assert_not_called()

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["status"], "duplicate")
        self.assertTrue(resp.data["duplicate"])

    def test_reconciliation_failure_rolls_back_event_and_allows_retry(self) -> None:
        raw_body = self._valid_payload(event_id="evt_retry_after_fail")
        sig = _sign_zoho(raw_body, _FIXED_NOW_MS)
        with (
            override_settings(PAYMENT_WEBHOOK_SECRET=_WEBHOOK_SECRET),
            patch(
                "domain.payments.webhook_security.time.time_ns",
                return_value=_FIXED_NOW_MS * 1_000_000,
            ),
        ):
            with patch(
                "infrastructure.payments.repositories.DjangoPaymentIntentRepository.update_intent_reconciliation",
                side_effect=DatabaseError("transient db error"),
            ):
                failed = self._post_raw(raw_body, sig)

            self.assertEqual(failed.status_code, status.HTTP_500_INTERNAL_SERVER_ERROR)
            self.assertEqual(PaymentWebhookEventModel.objects.count(), 0)
            self.assertEqual(PublicOrder.objects.filter(payment_intent_id=self.intent.id).count(), 0)
            self.intent.refresh_from_db()
            self.assertEqual(self.intent.status, "PENDING")

            retried = self._post_raw(raw_body, sig)
            self.assertEqual(retried.status_code, status.HTTP_200_OK)
            self.assertEqual(retried.data["status"], "PAID")
            self.assertFalse(retried.data["duplicate"])

        self.intent.refresh_from_db()
        self.assertEqual(self.intent.status, "PAID")
        stored = PaymentWebhookEventModel.objects.get(
            provider="ZOHO_PAY",
            provider_event_id="evt_retry_after_fail",
        )
        self.assertIsNotNone(stored.processed_at)

    def test_duplicate_unprocessed_event_is_an_idempotent_no_op(self) -> None:
        raw_body = self._valid_payload(event_id="evt_unprocessed_existing")
        sig = _sign_zoho(raw_body, _FIXED_NOW_MS)
        PaymentWebhookEventModel.objects.create(
            provider="ZOHO_PAY",
            provider_event_id="evt_unprocessed_existing",
            provider_order_id=self.intent.provider_order_id,
            event_type="payment.succeeded",
            raw_payload=json.loads(raw_body.decode("utf-8")),
            signature_valid=True,
            processed_at=None,
        )
        with (
            override_settings(PAYMENT_WEBHOOK_SECRET=_WEBHOOK_SECRET),
            patch(
                "domain.payments.webhook_security.time.time_ns",
                return_value=_FIXED_NOW_MS * 1_000_000,
            ),
        ):
            resp = self._post_raw(raw_body, sig)

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["status"], "duplicate")
        self.assertTrue(resp.data["duplicate"])
        self.intent.refresh_from_db()
        self.assertEqual(self.intent.status, "PENDING")
        stored = PaymentWebhookEventModel.objects.get(
            provider="ZOHO_PAY",
            provider_event_id="evt_unprocessed_existing",
        )
        self.assertIsNone(stored.processed_at)

    def test_verify_use_case_does_not_require_provider_order_id_or_set_processed_at(self) -> None:
        repo = DjangoPaymentWebhookEventRepository()
        self.assertIsInstance(repo, PaymentWebhookEventRepository)
        uc = VerifyZohoWebhookUseCase(repo)
        raw_body = json.dumps(
            {
                "event_id": 987654321,
                "event_type": "payout.paid",
                "event_object": {"payout": {"payout_id": "po_1"}},
            }
        ).encode("utf-8")
        result = uc.execute(
            raw_body=raw_body,
            signature_header=_sign_zoho(raw_body, _FIXED_NOW_MS),
            webhook_secret=_WEBHOOK_SECRET,
            now_ms=_FIXED_NOW_MS,
        )
        self.assertFalse(result["duplicate"])
        self.assertEqual(result["event_id"], "987654321")
        self.assertEqual(result["provider_order_id"], "")
        stored = PaymentWebhookEventModel.objects.get(
            provider="ZOHO_PAY",
            provider_event_id="987654321",
        )
        self.assertIsNone(stored.processed_at)


@unittest.skipUnless(
    connection.vendor == "postgresql",
    "True multi-connection row-lock contention requires PostgreSQL.",
)
class ZohoWebhookPostgresConcurrencyTests(TransactionTestCase):
    """Real multi-connection PostgreSQL concurrency tests for webhook deduplication."""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        with connection.cursor() as cursor:
            for ddl in _build_ddl_statements(True):
                cursor.execute(ddl)
            for ddl in _build_payment_intents_ddl(True):
                cursor.execute(ddl)

    @classmethod
    def tearDownClass(cls) -> None:
        cascade = " CASCADE" if connection.vendor == "postgresql" else ""
        with connection.cursor() as cursor:
            for table in (
                "payment_webhook_events",
                "payment_intents",
                "order_items",
                "orders",
                "canteen_daily_sequences",
                "menu_items",
                "canteens",
                "profiles",
                "tenants",
            ):
                cursor.execute(f"DROP TABLE IF EXISTS {table}{cascade}")
        super().tearDownClass()

    def setUp(self) -> None:
        self.tenant = PublicTenant.objects.create(
            id=uuid.uuid4(),
            name="PG Webhook Univ",
            slug="pg-wh-univ",
            is_active=True,
        )
        self.canteen = PublicCanteen.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            name="PG Canteen",
            is_active=True,
        )
        self.student = PublicProfile.objects.create(
            id=uuid.uuid4(),
            name="PG Student",
            role="STUDENT",
            tenant_id=self.tenant.id,
        )
        self.menu_item = PublicMenuItem.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            name="PG Webhook Meal",
            price="75.00",
        )
        self.intent = PaymentIntentModel.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            user_id=self.student.id,
            idempotency_key=str(uuid.uuid4()),
            request_hash="b" * 64,
            cart_snapshot={
                "items": [
                    {
                        "menu_item_id": str(self.menu_item.id),
                        "quantity": 1,
                        "unit_price_paise": 7500,
                        "line_amount_paise": 7500,
                    }
                ],
                "slot_label": "12:30",
                "target_date": _FIXED_UTC.date().isoformat(),
            },
            pickup_slot=_FIXED_UTC + timedelta(minutes=30),
            subtotal_paise=7500,
            gst_amount_paise=0,
            amount_paise=7500,
            currency="INR",
            provider="ZOHO_PAY",
            provider_order_id="zoho_pg_conc_001",
            payment_session_id="zoho_pg_sess_001",
            upi_uri="upi://pay?pa=test@upi",
            payment_url="https://payments.zoho.in/pay/zoho_pg_sess_001",
            status="PENDING",
            order_id=None,
            expires_at=_FIXED_UTC + timedelta(minutes=5),
            created_at=_FIXED_UTC,
        )

    def tearDown(self) -> None:
        PublicOrderItem.objects.all().delete()
        PublicOrder.objects.all().delete()
        PublicMenuItem.objects.all().delete()
        PaymentWebhookEventModel.objects.all().delete()
        PaymentIntentModel.objects.all().delete()
        PublicProfile.objects.all().delete()
        PublicCanteen.objects.all().delete()
        PublicTenant.objects.all().delete()

    def test_concurrent_requests_serialize_and_reconcile_only_once(self) -> None:
        raw_body = json.dumps(
            {
                "event_id": "evt_pg_concurrent_1",
                "event_type": "payment.succeeded",
                "event_object": {
                    "payments_session": {
                        "reference_id": self.intent.provider_order_id,
                        "status": "PAID",
                        "amount_paise": 7500,
                        "currency": "INR",
                    }
                },
            }
        ).encode("utf-8")
        sig = _sign_zoho(raw_body, _FIXED_NOW_MS)
        barrier = threading.Barrier(2)

        def send_request() -> tuple[int, dict]:
            close_old_connections()
            try:
                client = APIClient(enforce_csrf_checks=True)
                barrier.wait(timeout=5)
                resp = client.post(
                    _WEBHOOK_PATH,
                    data=raw_body,
                    content_type="application/json",
                    HTTP_X_ZOHO_WEBHOOK_SIGNATURE=sig,
                )
                return resp.status_code, dict(resp.data)
            finally:
                close_old_connections()

        with (
            override_settings(PAYMENT_WEBHOOK_SECRET=_WEBHOOK_SECRET),
            patch(
                "domain.payments.webhook_security.time.time_ns",
                return_value=_FIXED_NOW_MS * 1_000_000,
            ),
        ):
            with ThreadPoolExecutor(max_workers=2) as pool:
                f1 = pool.submit(send_request)
                f2 = pool.submit(send_request)
                results = [f1.result(timeout=15), f2.result(timeout=15)]

        self.assertEqual([r[0] for r in results], [200, 200])
        duplicates = [r[1]["duplicate"] for r in results]
        self.assertEqual(sorted(duplicates), [False, True])
        self.assertEqual(PaymentWebhookEventModel.objects.count(), 1)
        stored = PaymentWebhookEventModel.objects.get(
            provider="ZOHO_PAY",
            provider_event_id="evt_pg_concurrent_1",
        )
        self.assertIsNotNone(stored.processed_at)
        self.intent.refresh_from_db()
        self.assertEqual(self.intent.status, "PAID")

    def test_record_webhook_event_without_outer_transaction_handles_duplicates_and_retries(self) -> None:
        repo = DjangoPaymentWebhookEventRepository()

        # 1) Completed event: second call outside any outer transaction returns False without TransactionManagementError
        first_completed = repo.record_webhook_event_if_new(
            provider="ZOHO_PAY",
            provider_event_id="evt_no_outer_tx_completed",
            provider_order_id=self.intent.provider_order_id,
            event_type="payment.succeeded",
            raw_payload={"event_id": "evt_no_outer_tx_completed"},
            signature_valid=True,
            processed_at=_FIXED_UTC,
        )
        second_completed = repo.record_webhook_event_if_new(
            provider="ZOHO_PAY",
            provider_event_id="evt_no_outer_tx_completed",
            provider_order_id=self.intent.provider_order_id,
            event_type="payment.succeeded",
            raw_payload={"event_id": "evt_no_outer_tx_completed"},
            signature_valid=True,
            processed_at=_FIXED_UTC,
        )
        self.assertTrue(first_completed)
        self.assertFalse(second_completed)

        # 2) An existing unprocessed provider event is still a duplicate.
        first_unprocessed = repo.record_webhook_event_if_new(
            provider="ZOHO_PAY",
            provider_event_id="evt_no_outer_tx_unprocessed",
            provider_order_id=self.intent.provider_order_id,
            event_type="payment.succeeded",
            raw_payload={"event_id": "evt_no_outer_tx_unprocessed"},
            signature_valid=True,
            processed_at=None,
        )
        second_unprocessed = repo.record_webhook_event_if_new(
            provider="ZOHO_PAY",
            provider_event_id="evt_no_outer_tx_unprocessed",
            provider_order_id=self.intent.provider_order_id,
            event_type="payment.succeeded",
            raw_payload={"event_id": "evt_no_outer_tx_unprocessed"},
            signature_valid=True,
            processed_at=None,
        )
        self.assertTrue(first_unprocessed)
        self.assertFalse(second_unprocessed)

    def test_concurrent_process_payment_webhook_execute_serializes_and_reconciles_once(self) -> None:
        raw_body = json.dumps(
            {
                "event_id": "evt_pg_uc_execute_concurrent_1",
                "event_type": "payment.succeeded",
                "event_object": {
                    "payments_session": {
                        "reference_id": self.intent.provider_order_id,
                        "status": "PAID",
                        "amount_paise": 7500,
                        "currency": "INR",
                    }
                },
            }
        ).encode("utf-8")
        sig = _sign_zoho(raw_body, _FIXED_NOW_MS)
        barrier = threading.Barrier(2)

        def run_execute() -> dict:
            close_old_connections()
            try:
                use_case = ProcessPaymentWebhookUseCase(
                    DjangoUnitOfWork,
                    DjangoPaymentIntentRepository(),
                    settlement_handler=lambda *_args: uuid.uuid4(),
                )
                barrier.wait(timeout=5)
                return use_case.execute(
                    raw_body=raw_body,
                    signature_header=sig,
                    webhook_secret=_WEBHOOK_SECRET,
                    now_utc=_FIXED_UTC,
                )
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(run_execute)
            f2 = pool.submit(run_execute)
            results = [f1.result(timeout=15), f2.result(timeout=15)]

        self.assertEqual(sorted(r["status"] for r in results), ["PAID", "duplicate"])
        self.assertEqual(sorted(r["duplicate"] for r in results), [False, True])
        self.assertEqual(PaymentWebhookEventModel.objects.count(), 1)
        stored = PaymentWebhookEventModel.objects.get(
            provider="ZOHO_PAY",
            provider_event_id="evt_pg_uc_execute_concurrent_1",
        )
        self.assertIsNotNone(stored.processed_at)
        self.intent.refresh_from_db()
        self.assertEqual(self.intent.status, "PAID")
