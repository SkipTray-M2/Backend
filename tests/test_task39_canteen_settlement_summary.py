"""Tests for Task 39: Canteen Admin Daily & Date-Range Settlement Summary Endpoint."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import uuid

from django.db import connection
from django.test import SimpleTestCase, override_settings
from django.urls import resolve
from rest_framework import status
from rest_framework.test import APITestCase

from domain.payments.settlement_summary import compute_platform_commission_paise
from infrastructure.persistence.models import (
    PublicCanteen,
    PublicProfile,
    PublicTenant,
    PublicTenantSettings,
)
from infrastructure.persistence.payment_models import PaymentIntentModel
from interface.v1.tests import TEST_JWT_SECRET, _build_ddl_statements, _make_supabase_jwt
from interface.v1.views import CanteenSettlementSummaryView
from tests.test_payment_intents_api import _build_payment_intents_ddl

IST = timezone(timedelta(hours=5, minutes=30))


class SettlementCommissionUnitTests(SimpleTestCase):
    """Unit tests for integer-paise 3% commission rounding."""

    def test_exact_and_fractional_paise_half_up_rounding(self) -> None:
        self.assertEqual(compute_platform_commission_paise(0), 0)
        self.assertEqual(compute_platform_commission_paise(10000), 300)
        self.assertEqual(compute_platform_commission_paise(100000), 3000)
        # 25050 * 3 / 100 = 751.5 -> half-up = 752
        self.assertEqual(compute_platform_commission_paise(25050), 752)
        # 50 * 3 / 100 = 1.5 -> half-up = 2
        self.assertEqual(compute_platform_commission_paise(50), 2)
        # 16 * 3 / 100 = 0.48 -> 0; 17 * 3 / 100 = 0.51 -> 1
        self.assertEqual(compute_platform_commission_paise(16), 0)
        self.assertEqual(compute_platform_commission_paise(17), 1)
        # Large amount: ₹1,00,000.00 = 10,000,000 paise -> 300,000 paise
        self.assertEqual(compute_platform_commission_paise(10_000_000), 300_000)


@override_settings(
    SUPABASE_JWT_SECRET=TEST_JWT_SECRET,
    SUPABASE_URL="",
    SECURE_SSL_REDIRECT=False,
)
class CanteenSettlementSummaryAPITests(APITestCase):
    """Integration tests for GET /api/v1/canteen-admin/settlements/summary/."""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        is_pg = connection.vendor == "postgresql"
        with connection.cursor() as cursor:
            for ddl in _build_ddl_statements(is_pg):
                cursor.execute(ddl)
            for ddl in _build_payment_intents_ddl(is_pg):
                cursor.execute(ddl)
            pi_cols = {
                col.name
                for col in connection.introspection.get_table_description(cursor, "payment_intents")
            }
            if "refunded_at" not in pi_cols:
                dt_type = "TIMESTAMPTZ" if is_pg else "TEXT"
                cursor.execute(f"ALTER TABLE payment_intents ADD COLUMN refunded_at {dt_type} NULL")

    @classmethod
    def tearDownClass(cls) -> None:
        with connection.cursor() as cursor:
            for table in (
                "payment_webhook_events",
                "payment_intents",
                "orders",
                "canteens",
                "profiles",
                "tenant_settings",
                "tenants",
            ):
                cursor.execute(f"DROP TABLE IF EXISTS {table}")
        super().tearDownClass()

    def setUp(self) -> None:
        super().setUp()
        with connection.cursor() as cursor:
            for tbl in (
                "payment_intents",
                "canteens",
                "profiles",
                "tenant_settings",
                "tenants",
            ):
                cursor.execute(f"DELETE FROM {tbl}")

        self.tenant = PublicTenant.objects.create(
            id=uuid.uuid4(),
            name="Task39 Uni",
            slug="task39-uni",
            is_active=True,
        )
        PublicTenantSettings.objects.create(
            id=uuid.uuid4(),
            tenant=self.tenant,
            display_name="Task39 Uni",
        )
        self.other_tenant = PublicTenant.objects.create(
            id=uuid.uuid4(),
            name="Other Uni",
            slug="other-39-uni",
            is_active=True,
        )
        self.canteen = PublicCanteen.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            name="Main Canteen",
            is_active=True,
        )
        self.other_canteen = PublicCanteen.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            name="North Canteen",
            is_active=True,
        )
        self.other_tenant_canteen = PublicCanteen.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.other_tenant.id,
            name="Other Uni Canteen",
            is_active=True,
        )

        self.canteen_admin_id = uuid.uuid4()
        self.uni_admin_id = uuid.uuid4()
        self.student_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=self.canteen_admin_id,
            name="Canteen Admin",
            role="CANTEEN_ADMIN",
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
        )
        PublicProfile.objects.create(
            id=self.uni_admin_id,
            name="Uni Admin",
            role="UNI_ADMIN",
            tenant_id=self.tenant.id,
        )
        PublicProfile.objects.create(
            id=self.student_id,
            name="Student",
            role="STUDENT",
            tenant_id=self.tenant.id,
        )

        self.admin_headers = {
            "HTTP_AUTHORIZATION": f"Bearer {_make_supabase_jwt(self.canteen_admin_id, 'ca@uni.edu')}",
            "HTTP_X_TENANT_SLUG": self.tenant.slug,
        }
        self.student_headers = {
            "HTTP_AUTHORIZATION": f"Bearer {_make_supabase_jwt(self.student_id, 'st@uni.edu')}",
            "HTTP_X_TENANT_SLUG": self.tenant.slug,
        }
        self.uni_headers = {
            "HTTP_AUTHORIZATION": f"Bearer {_make_supabase_jwt(self.uni_admin_id, 'ua@uni.edu')}",
            "HTTP_X_TENANT_SLUG": self.tenant.slug,
        }

    def _create_intent(
        self,
        *,
        tenant_id: uuid.UUID | None = None,
        canteen_id: uuid.UUID | None = None,
        amount_paise: int,
        intent_status: str,
        created_at_ist: datetime,
        refunded_at_ist: datetime | None = None,
    ) -> PaymentIntentModel:
        utc_ts = created_at_ist.astimezone(timezone.utc)
        obj = PaymentIntentModel.objects.create(
            id=uuid.uuid4(),
            tenant_id=tenant_id or self.tenant.id,
            canteen_id=canteen_id or self.canteen.id,
            user_id=self.student_id,
            idempotency_key=str(uuid.uuid4()),
            request_hash=uuid.uuid4().hex,
            cart_snapshot=[],
            pickup_slot=utc_ts + timedelta(minutes=30),
            amount_paise=amount_paise,
            currency="INR",
            provider="ZOHO_PAY",
            provider_order_id=f"zp_{uuid.uuid4().hex[:12]}",
            status=intent_status,
            order_id=uuid.uuid4() if intent_status in ("PAID", "CONFIRMED") else None,
            expires_at=utc_ts + timedelta(minutes=5),
            created_at=utc_ts,
        )
        if refunded_at_ist is not None:
            refunded_utc = refunded_at_ist.astimezone(timezone.utc)
            is_sqlite = connection.vendor == "sqlite"
            db_id = obj.id.hex if is_sqlite else str(obj.id)
            with connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE payment_intents SET refunded_at = %s WHERE id = %s",
                    [refunded_utc, db_id],
                )
        return obj

    def test_settlement_summary_daily_and_range_calculations_and_exclusions(self) -> None:
        # Day 1 (2026-12-01 IST): 2 PAID (10000 + 25050 = 35050), 1 REFUNDED (5000)
        self._create_intent(
            amount_paise=10000,
            intent_status="PAID",
            created_at_ist=datetime(2026, 12, 1, 9, 0, tzinfo=IST),
        )
        self._create_intent(
            amount_paise=25050,
            intent_status="PAID",
            created_at_ist=datetime(2026, 12, 1, 23, 55, tzinfo=IST),  # near midnight IST
        )
        self._create_intent(
            amount_paise=5000,
            intent_status="REFUNDED",
            created_at_ist=datetime(2026, 12, 1, 14, 0, tzinfo=IST),
            refunded_at_ist=datetime(2026, 12, 1, 16, 0, tzinfo=IST),
        )
        # Non-eligible statuses on Day 1 must be excluded
        for excluded_status in ("CREATED", "PENDING", "FAILED", "EXPIRED", "REFUND_REQUIRED"):
            self._create_intent(
                amount_paise=9999,
                intent_status=excluded_status,
                created_at_ist=datetime(2026, 12, 1, 12, 0, tzinfo=IST),
            )
        # Other canteen & other tenant PAID intents must be excluded
        self._create_intent(
            canteen_id=self.other_canteen.id,
            amount_paise=40000,
            intent_status="PAID",
            created_at_ist=datetime(2026, 12, 1, 12, 0, tzinfo=IST),
        )
        self._create_intent(
            tenant_id=self.other_tenant.id,
            canteen_id=self.other_tenant_canteen.id,
            amount_paise=50000,
            intent_status="PAID",
            created_at_ist=datetime(2026, 12, 1, 12, 0, tzinfo=IST),
        )

        # Day 2 (2026-12-02 IST): no transactions (zero totals)
        # Day 3 (2026-12-03 IST): 1 PAID near midnight (100000)
        self._create_intent(
            amount_paise=100000,
            intent_status="PAID",
            created_at_ist=datetime(2026, 12, 3, 23, 59, 59, tzinfo=IST),
        )
        # Day 4 (2026-12-04 IST): outside range -> excluded
        self._create_intent(
            amount_paise=77700,
            intent_status="PAID",
            created_at_ist=datetime(2026, 12, 4, 0, 0, 0, tzinfo=IST),
        )

        # Even if query param tries to override canteen_id, authenticated canteen is enforced
        resp = self.client.get(
            f"/api/v1/canteen-admin/settlements/summary/?start_date=2026-12-01&end_date=2026-12-03&canteen_id={self.other_canteen.id}",
            **self.admin_headers,
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        data = resp.data
        self.assertEqual(data["canteen_id"], str(self.canteen.id))
        self.assertEqual(data["currency"], "INR")
        self.assertEqual(data["timezone"], "Asia/Kolkata")
        self.assertEqual(data["platform_commission_rate_percent"], 3)

        # Day 1: gross=35050, 3% half-up = 1052, net = 33998, refunded = 5000
        # Day 2: all zeros
        # Day 3: gross=100000, 3% = 3000, net = 97000, refunded = 0
        self.assertEqual(len(data["daily"]), 3)
        d1, d2, d3 = data["daily"]
        self.assertEqual(
            d1,
            {
                "date": "2026-12-01",
                "gross_paid_sales_paise": 35050,
                "platform_commission_paise": 1052,
                "net_canteen_payout_paise": 33998,
                "refunded_total_paise": 5000,
                "paid_count": 2,
                "refunded_count": 1,
            },
        )
        self.assertEqual(
            d2,
            {
                "date": "2026-12-02",
                "gross_paid_sales_paise": 0,
                "platform_commission_paise": 0,
                "net_canteen_payout_paise": 0,
                "refunded_total_paise": 0,
                "paid_count": 0,
                "refunded_count": 0,
            },
        )
        self.assertEqual(
            d3,
            {
                "date": "2026-12-03",
                "gross_paid_sales_paise": 100000,
                "platform_commission_paise": 3000,
                "net_canteen_payout_paise": 97000,
                "refunded_total_paise": 0,
                "paid_count": 1,
                "refunded_count": 0,
            },
        )

        # Overall totals reconcile with daily sum
        self.assertEqual(
            data["totals"],
            {
                "gross_paid_sales_paise": 135050,
                "platform_commission_paise": 4052,
                "net_canteen_payout_paise": 130998,
                "refunded_total_paise": 5000,
                "paid_count": 3,
                "refunded_count": 1,
            },
        )
        for val in data["totals"].values():
            self.assertIsInstance(val, int)

    def test_single_day_and_empty_range_return_zero_totals(self) -> None:
        resp = self.client.get(
            "/api/v1/canteen-admin/settlements/summary/?start_date=2026-12-10&end_date=2026-12-10",
            **self.admin_headers,
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(resp.data["daily"]), 1)
        self.assertEqual(resp.data["totals"]["gross_paid_sales_paise"], 0)
        self.assertEqual(resp.data["totals"]["platform_commission_paise"], 0)
        self.assertEqual(resp.data["totals"]["net_canteen_payout_paise"], 0)
        self.assertEqual(resp.data["totals"]["refunded_total_paise"], 0)

    def test_validation_errors_and_permissions(self) -> None:
        # Missing dates -> 400
        self.assertEqual(
            self.client.get("/api/v1/canteen-admin/settlements/summary/", **self.admin_headers).status_code,
            status.HTTP_400_BAD_REQUEST,
        )
        # Invalid format / impossible date -> 400
        self.assertEqual(
            self.client.get(
                "/api/v1/canteen-admin/settlements/summary/?start_date=2026-02-30&end_date=2026-03-01",
                **self.admin_headers,
            ).status_code,
            status.HTTP_400_BAD_REQUEST,
        )
        # start_date > end_date -> 400
        self.assertEqual(
            self.client.get(
                "/api/v1/canteen-admin/settlements/summary/?start_date=2026-12-10&end_date=2026-12-01",
                **self.admin_headers,
            ).status_code,
            status.HTTP_400_BAD_REQUEST,
        )
        # Unauthenticated -> 401
        self.assertEqual(
            self.client.get(
                "/api/v1/canteen-admin/settlements/summary/?start_date=2026-12-01&end_date=2026-12-01"
            ).status_code,
            status.HTTP_401_UNAUTHORIZED,
        )
        # Student & Uni Admin -> 403
        self.assertEqual(
            self.client.get(
                "/api/v1/canteen-admin/settlements/summary/?start_date=2026-12-01&end_date=2026-12-01",
                **self.student_headers,
            ).status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client.get(
                "/api/v1/canteen-admin/settlements/summary/?start_date=2026-12-01&end_date=2026-12-01",
                **self.uni_headers,
            ).status_code,
            status.HTTP_403_FORBIDDEN,
        )

    def test_url_resolution_max_range_ist_utc_boundary_confirmed_status_and_daily_rounding_reconciliation(
        self,
    ) -> None:
        # 1. URL resolves directly to CanteenSettlementSummaryView
        match = resolve("/api/v1/canteen-admin/settlements/summary/")
        self.assertIs(match.func.view_class, CanteenSettlementSummaryView)

        # 2. Max date range (> 366 days) -> 400 DATE_RANGE_TOO_LARGE
        over_max = self.client.get(
            "/api/v1/canteen-admin/settlements/summary/?start_date=2025-01-01&end_date=2026-01-03",
            **self.admin_headers,
        )
        self.assertEqual(over_max.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(over_max.data["code"], "DATE_RANGE_TOO_LARGE")

        # 3. IST-to-UTC boundary: 2026-12-01 00:15 IST == 2026-11-30 18:45 UTC
        #    Must be included in 2026-12-01..2026-12-02 IST, NOT 2026-11-30
        self._create_intent(
            amount_paise=50,
            intent_status="CONFIRMED",
            created_at_ist=datetime(2026, 12, 1, 0, 15, tzinfo=IST),
        )
        self._create_intent(
            amount_paise=50,
            intent_status="PAID",
            created_at_ist=datetime(2026, 12, 2, 12, 0, tzinfo=IST),
        )

        res = self.client.get(
            "/api/v1/canteen-admin/settlements/summary/?start_date=2026-12-01&end_date=2026-12-02",
            **self.admin_headers,
        )
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        # Day 1 (50p -> 2p commission) + Day 2 (50p -> 2p commission) => reconciled totals = 4p
        self.assertEqual(res.data["daily"][0]["platform_commission_paise"], 2)
        self.assertEqual(res.data["daily"][1]["platform_commission_paise"], 2)
        self.assertEqual(res.data["totals"]["gross_paid_sales_paise"], 100)
        self.assertEqual(res.data["totals"]["platform_commission_paise"], 4)
        self.assertEqual(res.data["totals"]["net_canteen_payout_paise"], 96)

        # 4. STAFF role and cross-tenant CANTEEN_ADMIN -> 403
        staff_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=staff_id,
            name="Staff",
            role="STAFF",
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
        )
        staff_headers = {
            "HTTP_AUTHORIZATION": f"Bearer {_make_supabase_jwt(staff_id, 'staff@uni.edu')}",
            "HTTP_X_TENANT_SLUG": self.tenant.slug,
        }
        self.assertEqual(
            self.client.get(
                "/api/v1/canteen-admin/settlements/summary/?start_date=2026-12-01&end_date=2026-12-02",
                **staff_headers,
            ).status_code,
            status.HTTP_403_FORBIDDEN,
        )

        cross_tenant_headers = {
            "HTTP_AUTHORIZATION": f"Bearer {_make_supabase_jwt(self.canteen_admin_id, 'ca@uni.edu')}",
            "HTTP_X_TENANT_SLUG": self.other_tenant.slug,
        }
        self.assertEqual(
            self.client.get(
                "/api/v1/canteen-admin/settlements/summary/?start_date=2026-12-01&end_date=2026-12-02",
                **cross_tenant_headers,
            ).status_code,
            status.HTTP_403_FORBIDDEN,
        )

    def test_range_vs_daily_commission_policy_invalid_policy_and_refunded_at_filtering(self) -> None:
        # Day 1: 50p PAID, Day 2: 50p PAID -> DAILY=4p (2+2), RANGE=3p (3% of 100p)
        self._create_intent(
            amount_paise=50,
            intent_status="PAID",
            created_at_ist=datetime(2026, 12, 1, 10, 0, tzinfo=IST),
        )
        self._create_intent(
            amount_paise=50,
            intent_status="PAID",
            created_at_ist=datetime(2026, 12, 2, 10, 0, tzinfo=IST),
        )
        # Refunded payment created on Nov 30, completed on Dec 1 (00:10 IST = Nov 30 18:40 UTC)
        self._create_intent(
            amount_paise=8000,
            intent_status="REFUNDED",
            created_at_ist=datetime(2026, 11, 30, 11, 0, tzinfo=IST),
            refunded_at_ist=datetime(2026, 12, 1, 0, 10, tzinfo=IST),
        )
        # REFUNDED payment with NULL refunded_at must be safely ignored (not attributed to created_at)
        self._create_intent(
            amount_paise=3000,
            intent_status="REFUNDED",
            created_at_ist=datetime(2026, 12, 2, 12, 0, tzinfo=IST),
            refunded_at_ist=None,
        )

        # 1. RANGE policy
        with override_settings(SETTLEMENT_COMMISSION_ROUNDING_POLICY="RANGE"):
            range_res = self.client.get(
                "/api/v1/canteen-admin/settlements/summary/?start_date=2026-12-01&end_date=2026-12-02",
                **self.admin_headers,
            )
        self.assertEqual(range_res.status_code, status.HTTP_200_OK)
        self.assertEqual(range_res.data["commission_rounding_policy"], "RANGE")
        self.assertEqual(range_res.data["totals"]["gross_paid_sales_paise"], 100)
        self.assertEqual(range_res.data["totals"]["platform_commission_paise"], 3)
        self.assertEqual(range_res.data["totals"]["net_canteen_payout_paise"], 97)
        self.assertEqual(range_res.data["totals"]["refunded_total_paise"], 8000)
        self.assertEqual(range_res.data["totals"]["refunded_count"], 1)
        self.assertEqual(range_res.data["daily"][0]["refunded_total_paise"], 8000)
        self.assertEqual(range_res.data["daily"][1]["refunded_total_paise"], 0)

        # 2. Nov 30 (before refund completion date) must NOT include the Dec 1 refund
        nov_res = self.client.get(
            "/api/v1/canteen-admin/settlements/summary/?start_date=2026-11-30&end_date=2026-11-30",
            **self.admin_headers,
        )
        self.assertEqual(nov_res.status_code, status.HTTP_200_OK)
        self.assertEqual(nov_res.data["totals"]["gross_paid_sales_paise"], 0)
        self.assertEqual(nov_res.data["totals"]["refunded_total_paise"], 0)

        # 3. Refunded-only date range (Dec 5 with only a refunded intent) -> 0 gross, 0 commission
        self._create_intent(
            amount_paise=4500,
            intent_status="REFUNDED",
            created_at_ist=datetime(2026, 12, 5, 9, 0, tzinfo=IST),
            refunded_at_ist=datetime(2026, 12, 5, 11, 0, tzinfo=IST),
        )
        ref_only = self.client.get(
            "/api/v1/canteen-admin/settlements/summary/?start_date=2026-12-05&end_date=2026-12-05",
            **self.admin_headers,
        )
        self.assertEqual(ref_only.status_code, status.HTTP_200_OK)
        self.assertEqual(ref_only.data["totals"]["gross_paid_sales_paise"], 0)
        self.assertEqual(ref_only.data["totals"]["platform_commission_paise"], 0)
        self.assertEqual(ref_only.data["totals"]["net_canteen_payout_paise"], 0)
        self.assertEqual(ref_only.data["totals"]["refunded_total_paise"], 4500)

        # 4. Invalid commission policy configuration -> 400 INVALID_COMMISSION_ROUNDING_POLICY
        with override_settings(SETTLEMENT_COMMISSION_ROUNDING_POLICY="WEEKLY"):
            bad_cfg = self.client.get(
                "/api/v1/canteen-admin/settlements/summary/?start_date=2026-12-01&end_date=2026-12-02",
                **self.admin_headers,
            )
        self.assertEqual(bad_cfg.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(bad_cfg.data["code"], "INVALID_COMMISSION_ROUNDING_POLICY")
