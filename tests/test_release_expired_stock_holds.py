"""Focused tests for ReleaseExpiredStockHoldsUseCase (Unit 9, PRD 6B-07)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone as dt_timezone
from decimal import Decimal
from unittest.mock import MagicMock, patch
import uuid

from django.core.management import call_command
from django.db import connection
from django.test import TestCase

from application.payments.release_expired_stock_holds import ReleaseExpiredStockHoldsUseCase
from infrastructure.persistence.models import (
    PublicInvProduct,
    PublicInvTransaction,
    PublicMenuItem,
)
from infrastructure.persistence.payment_models import PaymentIntentModel
from infrastructure.persistence.repositories import (
    DjangoInventoryRepository,
    DjangoMenuRepository,
    DjangoPaymentIntentRepository,
)
from infrastructure.persistence.uow import DjangoUnitOfWork


def _create_tables() -> None:
    is_pg = connection.vendor == "postgresql"
    uuid_t = "UUID" if is_pg else "TEXT"
    dt_t = "TIMESTAMPTZ" if is_pg else "TEXT"
    json_t = "JSONB" if is_pg else "TEXT"
    json_def = "'{}'::jsonb" if is_pg else "'{}'"

    ddls = [
        f"""
        CREATE TABLE IF NOT EXISTS inv_products (
            id {uuid_t} PRIMARY KEY,
            tenant_id {uuid_t} NOT NULL,
            canteen_id {uuid_t} NULL,
            product_name TEXT NOT NULL,
            category TEXT NULL,
            product_type TEXT NOT NULL DEFAULT 'PREPARED',
            sku TEXT NULL,
            purchase_price NUMERIC(10, 2) NULL,
            selling_price NUMERIC(10, 2) NOT NULL DEFAULT 0,
            current_stock INTEGER NOT NULL DEFAULT 0,
            min_stock INTEGER NOT NULL DEFAULT 0,
            expiry_date DATE NULL,
            created_at {dt_t} NOT NULL,
            updated_at {dt_t} NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS inv_transactions (
            id {uuid_t} PRIMARY KEY,
            tenant_id {uuid_t} NOT NULL,
            canteen_id {uuid_t} NULL,
            product_id {uuid_t} NOT NULL,
            transaction_type TEXT NOT NULL,
            quantity INTEGER NOT NULL,
            reference_id {uuid_t} NULL,
            notes TEXT NULL,
            created_by {uuid_t} NULL,
            created_at {dt_t} NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS menu_items (
            id {uuid_t} PRIMARY KEY,
            tenant_id {uuid_t} NOT NULL,
            canteen_id {uuid_t} NOT NULL,
            name TEXT NOT NULL,
            short_description TEXT NULL,
            veg_non_veg TEXT NOT NULL DEFAULT 'VEG',
            is_sold_out BOOLEAN NOT NULL DEFAULT FALSE,
            price NUMERIC(10, 2) NOT NULL,
            prep_time_minutes INTEGER NOT NULL DEFAULT 10,
            category TEXT NOT NULL DEFAULT 'Meals',
            gst_rate_percent NUMERIC(5, 2) NULL,
            hsn_code TEXT NULL,
            is_special BOOLEAN NOT NULL DEFAULT FALSE,
            special_tag TEXT NULL,
            special_expires_at {dt_t} NULL,
            inv_product_id {uuid_t} NULL,
            created_at {dt_t} NOT NULL,
            updated_at {dt_t} NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS payment_intents (
            id {uuid_t} PRIMARY KEY,
            tenant_id {uuid_t} NOT NULL,
            canteen_id {uuid_t} NOT NULL,
            user_id {uuid_t} NOT NULL,
            idempotency_key TEXT NOT NULL,
            request_hash TEXT NOT NULL,
            cart_snapshot {json_t} NOT NULL DEFAULT {json_def},
            pickup_slot {dt_t} NOT NULL,
            subtotal_paise INTEGER NOT NULL DEFAULT 0,
            gst_rate_percent NUMERIC(5, 2) NOT NULL DEFAULT 0.00,
            gst_amount_paise INTEGER NOT NULL DEFAULT 0,
            amount_paise INTEGER NOT NULL DEFAULT 0,
            is_tax_inclusive BOOLEAN NOT NULL DEFAULT TRUE,
            currency TEXT NOT NULL DEFAULT 'INR',
            provider TEXT NOT NULL DEFAULT 'ZOHO_PAY',
            provider_order_id TEXT NOT NULL UNIQUE,
            payment_session_id TEXT NOT NULL DEFAULT '',
            upi_uri TEXT NOT NULL DEFAULT '',
            payment_url TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'CREATED',
            order_id {uuid_t} NULL,
            transaction_reference_number TEXT NULL,
            expires_at {dt_t} NOT NULL,
            created_at {dt_t} NOT NULL
        )
        """,
    ]
    with connection.cursor() as cursor:
        for sql in ddls:
            cursor.execute(sql)


class ReleaseExpiredStockHoldsUseCaseTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        _create_tables()

    def setUp(self):
        self.tenant_id = uuid.uuid4()
        self.canteen_id = uuid.uuid4()
        self.user_id = uuid.uuid4()
        self.now_utc = datetime(2026, 12, 9, 12, 0, 0, tzinfo=dt_timezone.utc)

        self.product_a = PublicInvProduct.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            product_name="Samosa",
            current_stock=0,
        )
        self.product_b = PublicInvProduct.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            product_name="Chai",
            current_stock=5,
        )
        self.menu_item_a = PublicMenuItem.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            name="Samosa Plate",
            price=Decimal("30.00"),
            inv_product_id=self.product_a.id,
            is_sold_out=True,
        )
        self.menu_item_b = PublicMenuItem.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            name="Masala Chai",
            price=Decimal("15.00"),
            inv_product_id=self.product_b.id,
            is_sold_out=False,
        )

        self.use_case = ReleaseExpiredStockHoldsUseCase(
            uow_factory=DjangoUnitOfWork,
            payment_intent_repo=DjangoPaymentIntentRepository(),
            menu_repo=DjangoMenuRepository(),
            inventory_repo=DjangoInventoryRepository(),
        )

    def _create_intent(self, *, status="PENDING", expires_delta_seconds=-60, order_id=None, cart_snapshot=None):
        intent_uuid = uuid.uuid4()
        return PaymentIntentModel.objects.create(
            id=intent_uuid,
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            user_id=self.user_id,
            idempotency_key=str(uuid.uuid4()),
            request_hash="hash_" + intent_uuid.hex[:12],
            pickup_slot=self.now_utc + timedelta(hours=1),
            subtotal_paise=6000,
            gst_rate_percent=Decimal("0.00"),
            gst_amount_paise=0,
            amount_paise=6000,
            provider="ZOHO_PAY",
            provider_order_id=f"pi_{intent_uuid.hex}",
            order_id=order_id,
            status=status,
            cart_snapshot=cart_snapshot if cart_snapshot is not None else {},
            expires_at=self.now_utc + timedelta(seconds=expires_delta_seconds),
        )

    def test_past_expired_intent_is_expired_and_releases_stock_and_resyncs_sold_out(self):
        intent = self._create_intent(
            expires_delta_seconds=-10,
            cart_snapshot={"items": [{"menu_item_id": str(self.menu_item_a.id), "quantity": 2}]},
        )

        result = self.use_case.execute(now_utc=self.now_utc)

        self.assertEqual(result["expired_count"], 1)
        self.assertEqual(result["released_items_count"], 2)
        self.assertEqual(result["expired_intent_ids"], [intent.id])

        intent.refresh_from_db()
        self.product_a.refresh_from_db()
        self.menu_item_a.refresh_from_db()
        self.assertEqual(intent.status, "EXPIRED")
        self.assertTrue(intent.cart_snapshot["stock_released"])
        self.assertEqual(self.product_a.current_stock, 2)
        self.assertFalse(self.menu_item_a.is_sold_out)
        self.assertEqual(
            PublicInvTransaction.objects.filter(
                product_id=self.product_a.id,
                transaction_type="ADJUSTMENT",
                quantity=2,
            ).count(),
            1,
        )

    def test_exact_boundary_expires_at_equal_now_utc_is_expired(self):
        intent = self._create_intent(
            expires_delta_seconds=0,
            cart_snapshot={"items": [{"menu_item_id": str(self.menu_item_b.id), "quantity": 3}]},
        )

        result = self.use_case.execute(now_utc=self.now_utc)

        self.assertEqual(result["expired_count"], 1)
        intent.refresh_from_db()
        self.product_b.refresh_from_db()
        self.assertEqual(intent.status, "EXPIRED")
        self.assertEqual(self.product_b.current_stock, 8)

    def test_future_unpaid_intent_remains_pending(self):
        intent = self._create_intent(
            expires_delta_seconds=120,
            cart_snapshot={"items": [{"menu_item_id": str(self.menu_item_a.id), "quantity": 2}]},
        )

        result = self.use_case.execute(now_utc=self.now_utc)

        self.assertEqual(result["expired_count"], 0)
        intent.refresh_from_db()
        self.product_a.refresh_from_db()
        self.assertEqual(intent.status, "PENDING")
        self.assertEqual(self.product_a.current_stock, 0)

    def test_paid_refunded_failed_expired_and_linked_intents_are_not_reprocessed(self):
        paid = self._create_intent(status="PAID", expires_delta_seconds=-60)
        refund_req = self._create_intent(status="REFUND_REQUIRED", expires_delta_seconds=-60)
        refunded = self._create_intent(status="REFUNDED", expires_delta_seconds=-60)
        failed = self._create_intent(status="FAILED", expires_delta_seconds=-60)
        already_expired = self._create_intent(status="EXPIRED", expires_delta_seconds=-60)
        linked = self._create_intent(status="PENDING", expires_delta_seconds=-60, order_id=uuid.uuid4())

        result = self.use_case.execute(now_utc=self.now_utc)

        self.assertEqual(result["expired_count"], 0)
        for obj, expected in (
            (paid, "PAID"),
            (refund_req, "REFUND_REQUIRED"),
            (refunded, "REFUNDED"),
            (failed, "FAILED"),
            (already_expired, "EXPIRED"),
            (linked, "PENDING"),
        ):
            obj.refresh_from_db()
            self.assertEqual(obj.status, expected)

    def test_multiple_inventory_items_released_correctly(self):
        self._create_intent(
            expires_delta_seconds=-30,
            cart_snapshot={
                "items": [
                    {"menu_item_id": str(self.menu_item_a.id), "quantity": 4},
                    {"menu_item_id": str(self.menu_item_b.id), "quantity": 3},
                ]
            },
        )

        result = self.use_case.execute(now_utc=self.now_utc)

        self.assertEqual(result["expired_count"], 1)
        self.assertEqual(result["released_items_count"], 7)
        self.product_a.refresh_from_db()
        self.product_b.refresh_from_db()
        self.assertEqual(self.product_a.current_stock, 4)
        self.assertEqual(self.product_b.current_stock, 8)

    def test_idempotent_second_run_does_not_release_stock_twice(self):
        self._create_intent(
            expires_delta_seconds=-30,
            cart_snapshot={"items": [{"menu_item_id": str(self.menu_item_a.id), "quantity": 2}]},
        )

        first = self.use_case.execute(now_utc=self.now_utc)
        second = self.use_case.execute(now_utc=self.now_utc)

        self.assertEqual(first["expired_count"], 1)
        self.assertEqual(second["expired_count"], 0)
        self.assertEqual(second["released_items_count"], 0)
        self.product_a.refresh_from_db()
        self.assertEqual(self.product_a.current_stock, 2)
        self.assertEqual(PublicInvTransaction.objects.filter(product_id=self.product_a.id).count(), 1)

    def test_missing_or_already_released_reservation_handled_safely(self):
        no_res_intent = self._create_intent(expires_delta_seconds=-30, cart_snapshot={})
        already_released_intent = self._create_intent(
            expires_delta_seconds=-20,
            cart_snapshot={
                "stock_released": True,
                "items": [{"menu_item_id": str(self.menu_item_a.id), "quantity": 5}],
            },
        )

        result = self.use_case.execute(now_utc=self.now_utc)

        self.assertEqual(result["expired_count"], 2)
        self.assertEqual(result["released_items_count"], 0)
        no_res_intent.refresh_from_db()
        already_released_intent.refresh_from_db()
        self.product_a.refresh_from_db()
        self.assertEqual(no_res_intent.status, "EXPIRED")
        self.assertEqual(already_released_intent.status, "EXPIRED")
        self.assertEqual(self.product_a.current_stock, 0)

    def test_stock_release_failure_rolls_back_transaction(self):
        intent = self._create_intent(
            expires_delta_seconds=-30,
            cart_snapshot={"items": [{"menu_item_id": str(self.menu_item_a.id), "quantity": 2}]},
        )

        with patch.object(
            DjangoInventoryRepository,
            "append_transaction",
            side_effect=RuntimeError("Simulated DB failure"),
        ):
            with self.assertRaises(RuntimeError):
                self.use_case.execute(now_utc=self.now_utc)

        intent.refresh_from_db()
        self.product_a.refresh_from_db()
        self.assertEqual(intent.status, "PENDING")
        self.assertEqual(self.product_a.current_stock, 0)

    def test_batch_processing_respects_batch_size(self):
        for i in range(3):
            self._create_intent(
                expires_delta_seconds=-10 - i,
                cart_snapshot={"items": [{"menu_item_id": str(self.menu_item_b.id), "quantity": 1}]},
            )

        batch1 = self.use_case.execute(now_utc=self.now_utc, batch_size=2)
        batch2 = self.use_case.execute(now_utc=self.now_utc, batch_size=2)

        self.assertEqual(batch1["expired_count"], 2)
        self.assertEqual(batch2["expired_count"], 1)
        self.product_b.refresh_from_db()
        self.assertEqual(self.product_b.current_stock, 8)

    def test_select_for_update_skip_locked_used_on_postgresql(self):
        mock_qs = MagicMock()
        mock_qs.order_by.return_value = mock_qs
        mock_qs.select_for_update.return_value = mock_qs
        mock_qs.__getitem__.return_value = []

        repo = DjangoPaymentIntentRepository()
        with patch("infrastructure.persistence.repositories.connection") as mock_conn, patch.object(
            PaymentIntentModel.objects, "filter", return_value=mock_qs
        ):
            mock_conn.vendor = "postgresql"
            rows = repo.lock_expired_unpaid_intents(now_utc=self.now_utc, limit=25)

        self.assertEqual(rows, [])
        mock_qs.select_for_update.assert_called_once_with(skip_locked=True)

    def test_concurrent_workers_skip_locked_do_not_double_release(self):
        intent_1 = self._create_intent(
            expires_delta_seconds=-60,
            cart_snapshot={"items": [{"menu_item_id": str(self.menu_item_a.id), "quantity": 2}]},
        )
        intent_2 = self._create_intent(
            expires_delta_seconds=-50,
            cart_snapshot={"items": [{"menu_item_id": str(self.menu_item_b.id), "quantity": 3}]},
        )

        # Simulate PostgreSQL SKIP LOCKED behavior where worker 1 holds intent_1 and worker 2 gets only intent_2
        locked_ids = {intent_1.id}

        class SimSkipLockedRepo:
            def __init__(self, inner: DjangoPaymentIntentRepository, skip_ids: set[uuid.UUID]):
                self._inner = inner
                self._skip_ids = skip_ids

            def lock_expired_unpaid_intents(self, *, now_utc, limit=100):
                rows = self._inner.lock_expired_unpaid_intents(now_utc=now_utc, limit=limit)
                return [r for r in rows if r["id"] not in self._skip_ids]

            def mark_intent_expired(self, **kwargs):
                return self._inner.mark_intent_expired(**kwargs)

        worker2 = ReleaseExpiredStockHoldsUseCase(
            uow_factory=DjangoUnitOfWork,
            payment_intent_repo=SimSkipLockedRepo(DjangoPaymentIntentRepository(), locked_ids),
            menu_repo=DjangoMenuRepository(),
            inventory_repo=DjangoInventoryRepository(),
        )

        res2 = worker2.execute(now_utc=self.now_utc)
        self.assertEqual(res2["expired_intent_ids"], [intent_2.id])
        self.assertEqual(res2["released_items_count"], 3)

        res1 = self.use_case.execute(now_utc=self.now_utc)
        self.assertEqual(res1["expired_intent_ids"], [intent_1.id])
        self.assertEqual(res1["released_items_count"], 2)

        self.product_a.refresh_from_db()
        self.product_b.refresh_from_db()
        self.assertEqual(self.product_a.current_stock, 2)
        self.assertEqual(self.product_b.current_stock, 8)

    def test_only_reservations_key_releases_stock(self):
        self._create_intent(
            expires_delta_seconds=-30,
            cart_snapshot={"reservations": [{"product_id": str(self.product_a.id), "quantity": 3}]},
        )
        res = self.use_case.execute(now_utc=self.now_utc)
        self.assertEqual(res["released_items_count"], 3)
        self.product_a.refresh_from_db()
        self.assertEqual(self.product_a.current_stock, 3)

    def test_only_reserved_items_key_releases_stock(self):
        self._create_intent(
            expires_delta_seconds=-30,
            cart_snapshot={"reserved_items": [{"inv_product_id": str(self.product_b.id), "quantity": 4}]},
        )
        res = self.use_case.execute(now_utc=self.now_utc)
        self.assertEqual(res["released_items_count"], 4)
        self.product_b.refresh_from_db()
        self.assertEqual(self.product_b.current_stock, 9)

    def test_multiple_keys_same_products_do_not_double_release(self):
        self._create_intent(
            expires_delta_seconds=-30,
            cart_snapshot={
                "reservations": [{"product_id": str(self.product_a.id), "quantity": 2}],
                "reserved_items": [{"product_id": str(self.product_a.id), "quantity": 2}],
                "items": [{"menu_item_id": str(self.menu_item_a.id), "quantity": 2}],
            },
        )
        res = self.use_case.execute(now_utc=self.now_utc)
        self.assertEqual(res["released_items_count"], 2)
        self.product_a.refresh_from_db()
        self.assertEqual(self.product_a.current_stock, 2)

    def test_multiple_keys_different_products_uses_highest_precedence_only(self):
        self._create_intent(
            expires_delta_seconds=-30,
            cart_snapshot={
                "reservations": [{"product_id": str(self.product_a.id), "quantity": 2}],
                "items": [{"menu_item_id": str(self.menu_item_b.id), "quantity": 5}],
            },
        )
        res = self.use_case.execute(now_utc=self.now_utc)
        self.assertEqual(res["released_items_count"], 2)
        self.product_a.refresh_from_db()
        self.product_b.refresh_from_db()
        self.assertEqual(self.product_a.current_stock, 2)
        self.assertEqual(self.product_b.current_stock, 5)

    def test_invalid_and_malformed_reservation_entries_handled_safely(self):
        intent = self._create_intent(
            expires_delta_seconds=-30,
            cart_snapshot={
                "reservations": [
                    "not-a-dict",
                    {"product_id": "invalid-uuid", "quantity": 2},
                    {"product_id": str(self.product_a.id), "quantity": "bad-qty"},
                    {"product_id": str(self.product_a.id), "quantity": -3},
                    {"product_id": str(self.product_a.id), "quantity": 0},
                    {"product_id": str(self.product_b.id), "quantity": 2},
                ]
            },
        )
        res = self.use_case.execute(now_utc=self.now_utc)
        self.assertEqual(res["expired_count"], 1)
        self.assertEqual(res["released_items_count"], 2)
        intent.refresh_from_db()
        self.product_a.refresh_from_db()
        self.product_b.refresh_from_db()
        self.assertEqual(intent.status, "EXPIRED")
        self.assertEqual(self.product_a.current_stock, 0)
        self.assertEqual(self.product_b.current_stock, 7)

    def test_container_wiring_executes_release_expired_stock_holds(self):
        from interface.v1.container import build_use_cases

        self._create_intent(
            expires_delta_seconds=-30,
            cart_snapshot={"items": [{"menu_item_id": str(self.menu_item_a.id), "quantity": 2}]},
        )
        uc = build_use_cases()["release_expired_stock_holds"]
        res = uc.execute(now_utc=self.now_utc)
        self.assertEqual(res["expired_count"], 1)
        self.assertEqual(res["released_items_count"], 2)

    def test_created_status_expired_intent_is_also_swept(self):
        intent = self._create_intent(
            status="CREATED",
            expires_delta_seconds=-30,
            cart_snapshot={"items": [{"menu_item_id": str(self.menu_item_a.id), "quantity": 2}]},
        )
        res = self.use_case.execute(now_utc=self.now_utc)
        self.assertEqual(res["expired_count"], 1)
        intent.refresh_from_db()
        self.assertEqual(intent.status, "EXPIRED")

    def test_management_command_sweep_expired_stock_holds(self):
        intent = self._create_intent(
            status="PENDING",
            expires_delta_seconds=-300,
            cart_snapshot={"items": [{"menu_item_id": str(self.menu_item_a.id), "quantity": 2}]},
        )
        call_command("sweep_expired_stock_holds", "--batch-size", "10")
        intent.refresh_from_db()
        self.product_a.refresh_from_db()
        self.assertEqual(intent.status, "EXPIRED")
        self.assertEqual(self.product_a.current_stock, 2)

        # Empty batch second run succeeds cleanly
        call_command("sweep_expired_stock_holds")
