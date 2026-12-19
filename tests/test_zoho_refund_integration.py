"""Integration tests for Task 3: Zoho Payment Refund on Cancel & Kitchen Rejection."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.db import connection
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from application.payments.ports import GatewayAdapterError
from application.payments.use_cases import (
    ConfirmPaymentRefundUseCase,
    RefundOrderPaymentUseCase,
)
from domain.payments.entities import PaymentProvider, PaymentStatus
from infrastructure.payments.repositories import DjangoPaymentIntentRepository
from infrastructure.persistence.models import (
    PublicCanteen,
    PublicInvProduct,
    PublicMenuItem,
    PublicOrder,
    PublicOrderItem,
    PublicProfile,
    PublicTenant,
)
from infrastructure.persistence.payment_models import PaymentIntentModel
from infrastructure.persistence.uow import DjangoUnitOfWork
from interface.v1.tests import (
    TEST_JWT_SECRET,
    _build_ddl_statements,
    _make_supabase_jwt,
)
from tests.test_payment_intents_api import _build_payment_intents_ddl


def _build_order_ledger_ddl(is_postgres: bool) -> str:
    uuid_type = "UUID" if is_postgres else "TEXT"
    dt_type = "TIMESTAMPTZ" if is_postgres else "TEXT"
    return f"""
    CREATE TABLE IF NOT EXISTS order_ledger (
        id {uuid_type} PRIMARY KEY,
        tenant_id {uuid_type} NOT NULL,
        order_id {uuid_type} NOT NULL,
        student_id {uuid_type} NOT NULL,
        canteen_id {uuid_type} NOT NULL,
        payment_status TEXT NOT NULL DEFAULT 'PENDING',
        food_subtotal NUMERIC NOT NULL,
        commission_fee NUMERIC NOT NULL,
        target_net NUMERIC NOT NULL,
        gross_payable NUMERIC NOT NULL,
        gateway_fee NUMERIC NOT NULL,
        gw_deduction NUMERIC NOT NULL,
        net_settled NUMERIC NOT NULL,
        canteen_payable NUMERIC NOT NULL,
        platform_net NUMERIC NOT NULL,
        created_at {dt_type} NOT NULL,
        updated_at {dt_type} NOT NULL
    )
    """


class _FakeRefundGateway:
    def __init__(self, *, responses=None) -> None:
        self.calls: list[dict] = []
        self._responses = list(responses or [])

    def initiate_refund(
        self,
        *,
        provider_order_id: str,
        refund_id: str,
        amount_paise: int,
        reason: str,
    ):
        self.calls.append(
            {
                "provider_order_id": provider_order_id,
                "refund_id": refund_id,
                "amount_paise": amount_paise,
                "reason": reason,
            }
        )
        if self._responses:
            nxt = self._responses.pop(0)
            if isinstance(nxt, Exception):
                raise nxt
            return nxt
        return f"zoho_ref_{len(self.calls)}"


@override_settings(
    SUPABASE_JWT_SECRET=TEST_JWT_SECRET,
    SUPABASE_URL="",
    SECURE_SSL_REDIRECT=False,
)
class ZohoOrderRefundIntegrationTests(APITestCase):
    """End-to-end tests for CancelOrderUseCase & Kitchen Rejection refund lifecycle."""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        is_pg = connection.vendor == "postgresql"
        with connection.cursor() as cursor:
            for ddl in _build_ddl_statements(is_pg):
                cursor.execute(ddl)
            for ddl in _build_payment_intents_ddl(is_pg):
                cursor.execute(ddl)
            cursor.execute(_build_order_ledger_ddl(is_pg))

    def setUp(self) -> None:
        with connection.cursor() as cursor:
            for table in (
                "order_ledger",
                "payment_webhook_events",
                "payment_intents",
                "order_items",
                "orders",
                "menu_items",
                "inv_products",
                "canteens",
                "profiles",
                "tenants",
            ):
                cursor.execute(f"DELETE FROM {table}")

        self.tenant = PublicTenant.objects.create(
            id=uuid.uuid4(),
            name="Refund Univ",
            slug="refund-univ",
            is_active=True,
        )
        self.canteen = PublicCanteen.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            name="Central Canteen",
            code="CC",
            is_active=True,
        )
        self.student_id = uuid.uuid4()
        self.staff_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=self.student_id,
            name="Student One",
            role="STUDENT",
            tenant_id=self.tenant.id,
            must_change_password=False,
        )
        PublicProfile.objects.create(
            id=self.staff_id,
            name="Kitchen Staff",
            role="STAFF",
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            must_change_password=False,
        )
        self.student_token = _make_supabase_jwt(
            self.student_id,
            "student@refund-univ.edu",
        )
        self.staff_token = _make_supabase_jwt(
            self.staff_id,
            "staff@refund-univ.edu",
        )
        self.product = PublicInvProduct.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            product_name="Dosa Batter",
            current_stock=5,
            min_stock=1,
        )
        self.menu_item = PublicMenuItem.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            name="Masala Dosa",
            veg_non_veg="VEG",
            is_sold_out=False,
            price=Decimal("80.00"),
            prep_time_minutes=10,
            category="South Indian",
            inv_product_id=self.product.id,
        )

    def _create_order_with_intent(
        self,
        *,
        intent_status: str | None = PaymentStatus.PAID.value,
        user_id: uuid.UUID | None = None,
        provider_order_id: str | None = None,
    ) -> tuple[PublicOrder, PaymentIntentModel | None]:
        order_id = uuid.uuid4()
        intent: PaymentIntentModel | None = None
        if intent_status is not None:
            intent = PaymentIntentModel.objects.create(
                id=uuid.uuid4(),
                tenant_id=self.tenant.id,
                canteen_id=self.canteen.id,
                user_id=user_id or self.student_id,
                idempotency_key=str(uuid.uuid4()),
                request_hash="hash-refund-test",
                cart_snapshot=[],
                pickup_slot=datetime.now(UTC) + timedelta(minutes=30),
                subtotal_paise=8000,
                gst_rate_percent=Decimal("0.00"),
                gst_amount_paise=0,
                amount_paise=8000,
                is_tax_inclusive=True,
                currency="INR",
                provider=PaymentProvider.ZOHO_PAY.value,
                provider_order_id=provider_order_id or f"zoho_ord_{uuid.uuid4().hex[:10]}",
                status=intent_status,
                order_id=order_id,
                expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )
        order = PublicOrder.objects.create(
            id=order_id,
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            user_id=self.student_id,
            payment_intent_id=intent.id if intent else None,
            payment_status="PAID" if intent_status == PaymentStatus.PAID.value else "PENDING",
            status="PLACED",
            order_number=1,
            pickup_time="12:30",
            idempotency_key=uuid.uuid4(),
        )
        PublicOrderItem.objects.create(
            id=uuid.uuid4(),
            order_id=order.id,
            menu_item_id=self.menu_item.id,
            quantity=1,
            unit_price=Decimal("80.00"),
        )
        return order, intent

    def _ledger_rows_for_order(self, order_id: uuid.UUID) -> list[tuple]:
        db_order_id = order_id.hex if connection.vendor == "sqlite" else str(order_id)
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT id, payment_status, gross_payable FROM order_ledger WHERE order_id = %s",
                [db_order_id],
            )
            return cursor.fetchall()

    def test_cancel_paid_order_triggers_refund_reconciles_and_writes_ledger(self) -> None:
        order, intent = self._create_order_with_intent(
            intent_status=PaymentStatus.PAID.value,
            provider_order_id="zoho_ord_cancel_1",
        )
        fake_gateway = _FakeRefundGateway(responses=["zoho_refund_ref_123"])

        from interface.v1.container import build_use_cases as real_build

        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {self.student_token}",
            HTTP_X_TENANT_SLUG=self.tenant.slug,
        )
        with patch(
            "interface.v1.views.build_use_cases",
            side_effect=lambda **kw: real_build(payment_gateway={"ZOHO_PAY": fake_gateway}, **kw),
        ):
            resp = self.client.post(
                f"/api/v1/orders/{order.id}/cancel/",
                {"cancellation_reason": "Changed mind"},
                format="json",
            )

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.json()["status"], "CANCELLED")

        self.assertEqual(len(fake_gateway.calls), 1)
        self.assertEqual(fake_gateway.calls[0]["provider_order_id"], "zoho_ord_cancel_1")
        self.assertEqual(fake_gateway.calls[0]["amount_paise"], 8000)
        self.assertEqual(fake_gateway.calls[0]["refund_id"], f"refund-{intent.id}")

        intent.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual(intent.status, PaymentStatus.REFUNDED.value)
        self.assertEqual(intent.transaction_reference_number, "zoho_refund_ref_123")
        self.assertEqual(order.payment_status, PaymentStatus.REFUNDED.value)

        ledger_rows = self._ledger_rows_for_order(order.id)
        self.assertEqual(len(ledger_rows), 1)
        self.assertEqual(ledger_rows[0][1], PaymentStatus.REFUNDED.value)

    def test_cancel_unpaid_order_does_not_initiate_refund(self) -> None:
        order_no_intent, _ = self._create_order_with_intent(intent_status=None)
        order_failed, intent_failed = self._create_order_with_intent(
            intent_status=PaymentStatus.FAILED.value
        )
        fake_gateway = _FakeRefundGateway()

        from interface.v1.container import build_use_cases as real_build

        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {self.student_token}",
            HTTP_X_TENANT_SLUG=self.tenant.slug,
        )
        with patch(
            "interface.v1.views.build_use_cases",
            side_effect=lambda **kw: real_build(payment_gateway={"ZOHO_PAY": fake_gateway}, **kw),
        ):
            r1 = self.client.post(f"/api/v1/orders/{order_no_intent.id}/cancel/", {}, format="json")
            r2 = self.client.post(f"/api/v1/orders/{order_failed.id}/cancel/", {}, format="json")

        self.assertEqual(r1.status_code, status.HTTP_200_OK)
        self.assertEqual(r2.status_code, status.HTTP_200_OK)
        self.assertEqual(len(fake_gateway.calls), 0)
        intent_failed.refresh_from_db()
        self.assertEqual(intent_failed.status, PaymentStatus.FAILED.value)
        self.assertEqual(len(self._ledger_rows_for_order(order_no_intent.id)), 0)
        self.assertEqual(len(self._ledger_rows_for_order(order_failed.id)), 0)

    def test_kitchen_rejection_refunds_paid_order_and_blocks_duplicate_refund(self) -> None:
        order, intent = self._create_order_with_intent(
            intent_status=PaymentStatus.PAID.value,
            provider_order_id="zoho_ord_reject_1",
        )
        fake_gateway = _FakeRefundGateway(responses=["zoho_refund_reject_1"])

        from interface.v1.container import build_use_cases as real_build

        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {self.staff_token}",
            HTTP_X_TENANT_SLUG=self.tenant.slug,
        )
        with patch(
            "interface.api.v1.orders.kitchen_views.build_use_cases",
            side_effect=lambda **kw: real_build(payment_gateway={"ZOHO_PAY": fake_gateway}, **kw),
        ):
            r_reject = self.client.patch(
                f"/api/v1/orders/{order.id}/status",
                {"status": "REJECTED", "cancellation_reason": "Out of ingredients"},
                format="json",
            )
            r_repeat = self.client.patch(
                f"/api/v1/orders/{order.id}/status",
                {"status": "REJECTED", "cancellation_reason": "Retry reject"},
                format="json",
            )

        self.assertEqual(r_reject.status_code, status.HTTP_200_OK)
        self.assertEqual(r_reject.json()["status"], "REJECTED")
        self.assertEqual(r_repeat.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(len(fake_gateway.calls), 1)

        intent.refresh_from_db()
        self.assertEqual(intent.status, PaymentStatus.REFUNDED.value)
        self.assertEqual(len(self._ledger_rows_for_order(order.id)), 1)

    def test_timeout_or_gateway_failure_keeps_refund_required_and_retry_succeeds_idempotently(self) -> None:
        order, intent = self._create_order_with_intent(
            intent_status=PaymentStatus.PAID.value,
            provider_order_id="zoho_ord_retry_1",
        )
        fake_gateway = _FakeRefundGateway(
            responses=[
                GatewayAdapterError("Request timed out", status_code=504, provider="ZOHO_PAY"),
                "zoho_refund_after_retry",
            ]
        )

        from interface.v1.container import build_use_cases as real_build

        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {self.student_token}",
            HTTP_X_TENANT_SLUG=self.tenant.slug,
        )
        with patch(
            "interface.v1.views.build_use_cases",
            side_effect=lambda **kw: real_build(payment_gateway={"ZOHO_PAY": fake_gateway}, **kw),
        ):
            r_cancel = self.client.post(f"/api/v1/orders/{order.id}/cancel/", {}, format="json")

        self.assertEqual(r_cancel.status_code, status.HTTP_200_OK)
        intent.refresh_from_db()
        # Must remain REFUND_REQUIRED (not REFUNDED) when Zoho times out
        self.assertEqual(intent.status, PaymentStatus.REFUND_REQUIRED.value)
        self.assertEqual(len(self._ledger_rows_for_order(order.id)), 0)

        # Retry with the same RefundOrderPaymentUseCase uses same idempotency key
        refund_uc = RefundOrderPaymentUseCase(
            DjangoUnitOfWork,
            DjangoPaymentIntentRepository(),
            {"ZOHO_PAY": fake_gateway},
        )
        retried = refund_uc.initiate_and_reconcile_refund(
            intent_id=intent.id,
            order_id=order.id,
            reason="retry",
        )
        self.assertEqual(retried["status"], PaymentStatus.REFUNDED.value)
        self.assertEqual(len(fake_gateway.calls), 2)
        self.assertEqual(
            fake_gateway.calls[0]["refund_id"],
            fake_gateway.calls[1]["refund_id"],
        )

        # Subsequent call after REFUNDED does not hit gateway again
        refund_uc.initiate_and_reconcile_refund(intent_id=intent.id, order_id=order.id)
        self.assertEqual(len(fake_gateway.calls), 2)

        # Duplicate reconciliation does not duplicate ledger entries
        confirm_uc = ConfirmPaymentRefundUseCase(
            DjangoUnitOfWork,
            DjangoPaymentIntentRepository(),
        )
        confirm_uc.execute(intent_id=intent.id, refund_status="REFUNDED")
        self.assertEqual(len(self._ledger_rows_for_order(order.id)), 1)

    def test_pending_refund_response_does_not_mark_refunded(self) -> None:
        order, intent = self._create_order_with_intent(
            intent_status=PaymentStatus.PAID.value,
            provider_order_id="zoho_ord_pending_1",
        )
        fake_gateway = _FakeRefundGateway(
            responses=[{"refund": {"refund_id": "zoho_ref_pending", "status": "pending"}}]
        )
        refund_uc = RefundOrderPaymentUseCase(
            DjangoUnitOfWork,
            DjangoPaymentIntentRepository(),
            {"ZOHO_PAY": fake_gateway},
        )
        with DjangoUnitOfWork():
            refund_uc.mark_refund_required_for_order(
                order={
                    "id": order.id,
                    "tenant_id": order.tenant_id,
                    "user_id": order.user_id,
                    "canteen_id": order.canteen_id,
                    "payment_intent_id": order.payment_intent_id,
                }
            )
        res = refund_uc.initiate_and_reconcile_refund(intent_id=intent.id, order_id=order.id)
        self.assertEqual(res["status"], PaymentStatus.REFUND_REQUIRED.value)
        intent.refresh_from_db()
        self.assertEqual(intent.status, PaymentStatus.REFUND_REQUIRED.value)
        self.assertEqual(len(self._ledger_rows_for_order(order.id)), 0)
