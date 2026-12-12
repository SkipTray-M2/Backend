"""Unit 59 security test matrix: profile-derived tenant_id & cross-tenant isolation."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from django.db import connection
from django.test import RequestFactory, override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from domain.canteens.entities import MenuItemEntity
from domain.common.exceptions import NotFoundDomainException
from domain.payments.entities import PaymentProvider, PaymentStatus
from infrastructure.auth.authentication import AuthenticatedSupabaseUser
from infrastructure.auth.permissions import ResolveTenantPermission
from infrastructure.persistence.models import (
    PublicCanteen,
    PublicItemReview,
    PublicMenuItem,
    PublicOrder,
    PublicProfile,
    PublicTenant,
    PublicTenantSettings,
)
from infrastructure.persistence.payment_models import PaymentIntentModel
from infrastructure.persistence.repositories import DjangoMenuRepository
from interface.v1.tests import (
    TEST_JWT_SECRET,
    _build_ddl_statements,
    _make_supabase_jwt,
)


@override_settings(
    SUPABASE_JWT_SECRET=TEST_JWT_SECRET,
    SUPABASE_URL="",
    SECURE_SSL_REDIRECT=False,
)
class Unit59TenantIsolationTests(APITestCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        is_pg = connection.vendor == "postgresql"
        uuid_t = "UUID" if is_pg else "TEXT"
        dt_t = "TIMESTAMPTZ" if is_pg else "TEXT"
        json_t = "JSONB" if is_pg else "TEXT"
        json_def = "'[]'::jsonb" if is_pg else "'[]'"
        gst_t = "NUMERIC(5,2)" if is_pg else "REAL"
        with connection.cursor() as cursor:
            for ddl in _build_ddl_statements(is_pg):
                cursor.execute(ddl)
            cursor.execute(
                f"""
                CREATE TABLE IF NOT EXISTS payment_intents (
                    id {uuid_t} PRIMARY KEY,
                    tenant_id {uuid_t} NOT NULL,
                    canteen_id {uuid_t} NOT NULL,
                    user_id {uuid_t} NOT NULL,
                    idempotency_key VARCHAR(128) NOT NULL,
                    request_hash VARCHAR(128) NOT NULL,
                    cart_snapshot {json_t} NOT NULL DEFAULT {json_def},
                    pickup_slot {dt_t} NOT NULL,
                    subtotal_paise INTEGER NOT NULL DEFAULT 0,
                    gst_rate_percent {gst_t} NOT NULL DEFAULT 0.00,
                    gst_amount_paise INTEGER NOT NULL DEFAULT 0,
                    amount_paise INTEGER NOT NULL,
                    is_tax_inclusive BOOLEAN NOT NULL DEFAULT TRUE,
                    currency VARCHAR(8) NOT NULL DEFAULT 'INR',
                    provider VARCHAR(32) NOT NULL,
                    provider_order_id VARCHAR(128) UNIQUE NOT NULL,
                    payment_session_id VARCHAR(255) NOT NULL DEFAULT '',
                    upi_uri TEXT NOT NULL DEFAULT '',
                    payment_url TEXT NOT NULL DEFAULT '',
                    status VARCHAR(32) NOT NULL,
                    order_id {uuid_t} NULL,
                    transaction_reference_number TEXT NULL,
                    expires_at {dt_t} NOT NULL,
                    created_at {dt_t} NOT NULL
                )
                """
            )

    @classmethod
    def tearDownClass(cls) -> None:
        is_pg = connection.vendor == "postgresql"
        cascade = " CASCADE" if is_pg else ""
        with connection.cursor() as cursor:
            cursor.execute(f"DROP TABLE IF EXISTS payment_intents{cascade}")
            for table in (
                "order_security_audit_log",
                "admin_provisioning_audit_log",
                "item_reviews",
                "orders",
                "menu_items",
                "canteens",
                "profiles",
                "tenant_settings",
                "tenants",
            ):
                cursor.execute(f"DROP TABLE IF EXISTS {table}{cascade}")
        super().tearDownClass()

    def setUp(self) -> None:
        now = datetime.now(UTC)
        self.tenant_a = PublicTenant.objects.create(
            id=uuid.uuid4(),
            name="Alpha University",
            slug="alpha-uni",
            is_active=True,
            created_at=now,
        )
        PublicTenantSettings.objects.create(
            tenant_id=self.tenant_a.id,
            display_name="Alpha Dining Secret",
            primary_color="#111111",
            timezone="Asia/Kolkata",
        )
        self.tenant_b = PublicTenant.objects.create(
            id=uuid.uuid4(),
            name="Beta University",
            slug="beta-uni",
            is_active=True,
            created_at=now,
        )
        PublicTenantSettings.objects.create(
            tenant_id=self.tenant_b.id,
            display_name="Beta Dining Secret",
            primary_color="#222222",
            timezone="Asia/Kolkata",
        )

        self.canteen_a = PublicCanteen.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_a.id,
            name="Alpha Canteen",
            code="AC1",
            is_active=True,
        )
        self.canteen_b = PublicCanteen.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_b.id,
            name="Beta Canteen",
            code="BC1",
            is_active=True,
        )

        self.item_b = PublicMenuItem.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_b.id,
            canteen_id=self.canteen_b.id,
            name="Beta Masala Dosa",
            price=Decimal("60.00"),
            is_sold_out=False,
        )
        self.order_b = PublicOrder.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_b.id,
            canteen_id=self.canteen_b.id,
            user_id=uuid.uuid4(),
            status="PLACED",
            created_at=now,
        )
        self.intent_b = PaymentIntentModel.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_b.id,
            canteen_id=self.canteen_b.id,
            user_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            request_hash="hash-b",
            cart_snapshot=[],
            pickup_slot=now + timedelta(minutes=30),
            subtotal_paise=6000,
            gst_rate_percent=Decimal("5.00"),
            gst_amount_paise=286,
            amount_paise=6000,
            is_tax_inclusive=True,
            currency="INR",
            provider=PaymentProvider.ZOHO_PAY.value,
            provider_order_id="zp_beta_1",
            status=PaymentStatus.PENDING.value,
            expires_at=now + timedelta(minutes=5),
        )

        self.super_admin_id = uuid.uuid4()
        self.uni_admin_a_id = uuid.uuid4()
        self.canteen_admin_a_id = uuid.uuid4()
        self.staff_a_id = uuid.uuid4()
        self.student_a_id = uuid.uuid4()

        PublicProfile.objects.create(
            id=self.super_admin_id,
            name="Super",
            role="SUPER_ADMIN",
            tenant_id=None,
            must_change_password=False,
        )
        PublicProfile.objects.create(
            id=self.uni_admin_a_id,
            name="Uni Admin A",
            role="UNI_ADMIN",
            tenant_id=self.tenant_a.id,
            must_change_password=False,
        )
        PublicProfile.objects.create(
            id=self.canteen_admin_a_id,
            name="Canteen Admin A",
            role="CANTEEN_ADMIN",
            tenant_id=self.tenant_a.id,
            canteen_id=self.canteen_a.id,
            must_change_password=False,
        )
        PublicProfile.objects.create(
            id=self.staff_a_id,
            name="Staff A",
            role="STAFF",
            tenant_id=self.tenant_a.id,
            canteen_id=self.canteen_a.id,
            must_change_password=False,
        )
        PublicProfile.objects.create(
            id=self.student_a_id,
            name="Student A",
            role="STUDENT",
            tenant_id=self.tenant_a.id,
            must_change_password=False,
        )

        self.super_token = _make_supabase_jwt(self.super_admin_id, "super@skiptray.in")
        self.uni_a_token = _make_supabase_jwt(self.uni_admin_a_id, "unia@alpha.edu")
        self.canteen_a_token = _make_supabase_jwt(self.canteen_admin_a_id, "cana@alpha.edu")
        self.staff_a_token = _make_supabase_jwt(self.staff_a_id, "staffa@alpha.edu")
        self.student_a_token = _make_supabase_jwt(self.student_a_id, "stua@alpha.edu")

    def test_uni_admin_settings_and_canteens_derive_tenant_from_profile_without_headers(self) -> None:
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.uni_a_token}")

        # No X-Tenant-Slug and no ?tenant= -> must still resolve Alpha via profile.tenant_id
        r_settings = self.client.get("/api/v1/tenants/current/settings")
        self.assertEqual(r_settings.status_code, status.HTTP_200_OK)
        self.assertEqual(r_settings.json()["display_name"], "Alpha Dining Secret")

        r_canteens = self.client.get("/api/v1/canteens")
        self.assertEqual(r_canteens.status_code, status.HTTP_200_OK)
        canteen_ids = {c["id"] for c in r_canteens.json()["results"]}
        self.assertEqual(canteen_ids, {str(self.canteen_a.id)})

    def test_permission_attaches_profile_tenant_and_canteen_and_allows_unbound_super_admin(self) -> None:
        permission = ResolveTenantPermission()
        view = type("View", (), {"kwargs": {}})()
        request_factory = RequestFactory()

        for user_id, name, role in (
            (self.canteen_admin_a_id, "Canteen Admin A", "CANTEEN_ADMIN"),
            (self.staff_a_id, "Staff A", "STAFF"),
        ):
            user = AuthenticatedSupabaseUser(
                id=user_id,
                email=None,
                name=name,
                role=role,
                tenant_id=self.tenant_a.id,
                canteen_id=self.canteen_a.id,
                must_change_password=False,
            )
            request = request_factory.get("/api/v1/orders/active?tenant=alpha-uni")
            request.user = user
            self.assertTrue(permission.has_permission(request, view))
            self.assertEqual(request.tenant.id, self.tenant_a.id)
            self.assertEqual(request.canteen.id, self.canteen_a.id)

        mismatched_canteen_user = AuthenticatedSupabaseUser(
            id=self.staff_a_id,
            email=None,
            name="Staff A",
            role="STAFF",
            tenant_id=self.tenant_a.id,
            canteen_id=self.canteen_b.id,
            must_change_password=False,
        )
        mismatched_canteen_request = request_factory.get("/api/v1/orders/active")
        mismatched_canteen_request.user = mismatched_canteen_user
        self.assertFalse(permission.has_permission(mismatched_canteen_request, view))

        super_admin = AuthenticatedSupabaseUser(
            id=self.super_admin_id,
            email=None,
            name="Super",
            role="SUPER_ADMIN",
            tenant_id=None,
            canteen_id=None,
            must_change_password=False,
        )
        platform_request = request_factory.get(
            "/api/v1/platform?tenant=beta-uni",
            HTTP_X_TENANT_SLUG="beta-uni",
        )
        platform_request.user = super_admin
        self.assertTrue(permission.has_permission(platform_request, view))
        self.assertIsNone(platform_request.tenant)
        self.assertIsNone(platform_request.canteen)

    def test_forged_slug_query_and_tenant_id_rejected_across_campus_endpoints(self) -> None:
        # 1) UNI_ADMIN forged X-Tenant-Slug, ?tenant=, X-Tenant-ID, and conflicting headers/query
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.uni_a_token}")
        for endpoint in (
            "/api/v1/tenants/current/settings",
            "/api/v1/canteens",
            "/api/v1/payments/intents",
            "/api/v1/audit/strikes",
        ):
            self.assertEqual(
                self.client.get(endpoint, HTTP_X_TENANT_SLUG="beta-uni").status_code,
                status.HTTP_403_FORBIDDEN,
            )
            self.assertEqual(
                self.client.get(f"{endpoint}?tenant=beta-uni").status_code,
                status.HTTP_403_FORBIDDEN,
            )
            self.assertEqual(
                self.client.get(
                    f"{endpoint}?tenant=beta-uni",
                    HTTP_X_TENANT_SLUG="alpha-uni",
                ).status_code,
                status.HTTP_403_FORBIDDEN,
            )
            self.assertEqual(
                self.client.get(endpoint, HTTP_X_TENANT_SLUG="unknown-slug").status_code,
                status.HTTP_403_FORBIDDEN,
            )
            self.assertEqual(
                self.client.get(endpoint, HTTP_X_TENANT_ID=str(self.tenant_b.id)).status_code,
                status.HTTP_403_FORBIDDEN,
            )

        self.assertEqual(
            self.client.get(
                "/api/v1/tenants/current/settings?tenant=alpha-uni&tenant=beta-uni"
            ).status_code,
            status.HTTP_403_FORBIDDEN,
        )

        # Empty X-Tenant-Slug falls back safely to authenticated profile (Alpha, never Beta)
        r_empty = self.client.get("/api/v1/tenants/current/settings", HTTP_X_TENANT_SLUG="")
        self.assertEqual(r_empty.status_code, status.HTTP_200_OK)
        self.assertEqual(r_empty.json()["display_name"], "Alpha Dining Secret")

        # 2) STUDENT forged ?tenant= and X-Tenant-Slug on consumer endpoints -> 403
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.student_a_token}")
        self.assertEqual(
            self.client.get("/api/v1/orders/active?tenant=beta-uni").status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client.get("/api/v1/orders/active", HTTP_X_TENANT_SLUG="beta-uni").status_code,
            status.HTTP_403_FORBIDDEN,
        )

    def test_forged_json_tenant_id_cannot_create_or_mutate_other_tenant_resources(self) -> None:
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.uni_a_token}")
        r_create = self.client.post(
            "/api/v1/canteens",
            {"name": "Injected Canteen", "code": "INJ1", "tenant_id": str(self.tenant_b.id)},
            format="json",
        )
        self.assertEqual(r_create.status_code, status.HTTP_201_CREATED)
        self.assertEqual(r_create.json()["tenant_id"], str(self.tenant_a.id))
        self.assertFalse(PublicCanteen.objects.filter(tenant_id=self.tenant_b.id, code="INJ1").exists())

    def test_cross_tenant_resource_id_attacks_return_403_or_404_without_mutation(self) -> None:
        # UNI_ADMIN A cannot update or delete Canteen B
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.uni_a_token}")
        self.assertIn(
            self.client.patch(
                f"/api/v1/canteens/{self.canteen_b.id}",
                {"name": "Hacked"},
                format="json",
            ).status_code,
            (status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND),
        )
        self.assertIn(
            self.client.delete(f"/api/v1/canteens/{self.canteen_b.id}").status_code,
            (status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND),
        )
        self.canteen_b.refresh_from_db()
        self.assertEqual(self.canteen_b.name, "Beta Canteen")

        # CANTEEN_ADMIN A cannot mutate Canteen B's menu item
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.canteen_a_token}")
        self.assertIn(
            self.client.patch(
                f"/api/v1/canteens/items/{self.item_b.id}/sold-out",
                {"is_sold_out": True},
                format="json",
            ).status_code,
            (status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND),
        )
        self.item_b.refresh_from_db()
        self.assertFalse(self.item_b.is_sold_out)

        # STAFF A cannot transition Canteen B's order
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.staff_a_token}")
        self.assertIn(
            self.client.patch(
                f"/api/v1/orders/{self.order_b.id}/status",
                {"status": "ACCEPTED"},
                format="json",
            ).status_code,
            (status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND),
        )
        self.order_b.refresh_from_db()
        self.assertEqual(self.order_b.status, "PLACED")

        # STUDENT A cannot read Tenant B's payment intent
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.student_a_token}")
        self.assertIn(
            self.client.get(f"/api/v1/payments/intents/{self.intent_b.id}/status").status_code,
            (status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND),
        )

    def test_super_admin_and_account_me_regression(self) -> None:
        # Unauthenticated rejected
        self.client.credentials()
        self.assertEqual(
            self.client.get("/api/v1/tenants/current/settings").status_code,
            status.HTTP_401_UNAUTHORIZED,
        )

        # /api/v1/accounts/me ignores forged X-Tenant-Slug and returns profile-bound tenant
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.uni_a_token}")
        r_me = self.client.get("/api/v1/accounts/me", HTTP_X_TENANT_SLUG="beta-uni")
        self.assertEqual(r_me.status_code, status.HTTP_200_OK)
        self.assertEqual(r_me.json()["tenant"]["id"], str(self.tenant_a.id))

        # SUPER_ADMIN platform listing works
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.super_token}")
        r_tenants = self.client.get("/api/v1/super-admin/tenants")
        self.assertEqual(r_tenants.status_code, status.HTTP_200_OK)

    def test_cross_tenant_put_canteen_order_creation_and_review_reply_blocked(self) -> None:
        # 1) Cross-tenant PUT canteen update -> 403/404, no mutation
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.uni_a_token}")
        r_put = self.client.put(
            f"/api/v1/canteens/{self.canteen_b.id}",
            {"name": "Put Hacked", "code": "HACK", "is_active": False},
            format="json",
        )
        self.assertIn(r_put.status_code, (status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND))
        self.canteen_b.refresh_from_db()
        self.assertEqual(self.canteen_b.name, "Beta Canteen")
        self.assertTrue(self.canteen_b.is_active)

        # 2) Cross-tenant order creation using another tenant's canteen ID -> rejected, no order created
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.student_a_token}")
        initial_order_count = PublicOrder.objects.count()
        r_order_canteen = self.client.post(
            "/api/v1/orders/",
            {
                "canteen_id": str(self.canteen_b.id),
                "pickup_time": "12:30",
                "is_takeaway": False,
                "idempotency_key": str(uuid.uuid4()),
                "items": [{"menu_item_id": str(self.item_b.id), "quantity": 1}],
            },
            format="json",
        )
        self.assertIn(
            r_order_canteen.status_code,
            (status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND, status.HTTP_400_BAD_REQUEST),
        )
        self.assertEqual(PublicOrder.objects.count(), initial_order_count)

        # 3) Cross-tenant order creation using own canteen ID + another tenant's menu item ID -> rejected
        r_order_item = self.client.post(
            "/api/v1/orders/",
            {
                "canteen_id": str(self.canteen_a.id),
                "pickup_time": "12:30",
                "is_takeaway": False,
                "idempotency_key": str(uuid.uuid4()),
                "items": [{"menu_item_id": str(self.item_b.id), "quantity": 1}],
            },
            format="json",
        )
        self.assertIn(
            r_order_item.status_code,
            (status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND, status.HTTP_400_BAD_REQUEST),
        )
        self.assertEqual(PublicOrder.objects.count(), initial_order_count)

        # 4) Cross-tenant review reply -> 403, admin_reply remains None
        review_b = PublicItemReview.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_b.id,
            order_id=self.order_b.id,
            menu_item_id=self.item_b.id,
            user_id=self.order_b.user_id,
            rating=5,
            feedback_text="Great dosa",
            admin_reply=None,
        )
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.canteen_a_token}")
        r_reply = self.client.post(
            f"/api/v1/reviews/{review_b.id}/reply",
            {"admin_reply": "Cross-tenant reply"},
            format="json",
        )
        self.assertEqual(r_reply.status_code, status.HTTP_403_FORBIDDEN)
        review_b.refresh_from_db()
        self.assertIsNone(review_b.admin_reply)

        # 5) Repository-level DjangoMenuRepository tenant_id defense-in-depth
        menu_repo = DjangoMenuRepository()
        with self.assertRaises(NotFoundDomainException):
            menu_repo.upsert_menu_item(
                tenant_id=self.tenant_a.id,
                canteen_id=self.canteen_b.id,
                item_id=self.item_b.id,
                entity=MenuItemEntity(
                    name="Mutated",
                    price=Decimal("10.00"),
                    veg_non_veg="VEG",
                    category="Snacks",
                    prep_time_minutes=5,
                ),
            )
        self.assertIsNone(
            menu_repo.partial_update_menu_item(
                tenant_id=self.tenant_a.id,
                canteen_id=self.canteen_b.id,
                item_id=self.item_b.id,
                updates={"is_sold_out": True},
            )
        )
        self.assertFalse(
            menu_repo.delete_menu_item(
                tenant_id=self.tenant_a.id,
                canteen_id=self.canteen_b.id,
                item_id=self.item_b.id,
            )
        )
        self.item_b.refresh_from_db()
        self.assertEqual(self.item_b.name, "Beta Masala Dosa")
        self.assertFalse(self.item_b.is_sold_out)
