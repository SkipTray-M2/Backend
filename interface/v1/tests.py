"""Tests for PRD 5B Super Admin Platform Control Plane (/api/v1/)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone as dt_timezone
from unittest.mock import patch
import uuid

from django.db import connection
from django.test import override_settings
import jwt
from rest_framework import status
from rest_framework.test import APITestCase

from domain.common.exceptions import EmailExistsException
from infrastructure.persistence.models import (
    PublicAdminProvisioningAuditLog,
    PublicCanteen,
    PublicOrder,
    PublicOrderSecurityAuditLog,
    PublicProfile,
    PublicTenant,
    PublicTenantSettings,
)

TEST_JWT_SECRET = "test-only-hs256-secret-32-bytes-minimum!"

def _build_ddl_statements(is_postgres: bool) -> list[str]:
    uuid_type = "UUID" if is_postgres else "TEXT"
    dt_type = "TIMESTAMPTZ" if is_postgres else "TEXT"
    date_type = "DATE" if is_postgres else "TEXT"
    inet_type = "INET" if is_postgres else "TEXT"
    json_type = "JSONB" if is_postgres else "TEXT"
    json_default = "'{}'::jsonb" if is_postgres else "'{}'"
    json_list_default = "'[]'::jsonb" if is_postgres else "'[]'"
    num_type = "NUMERIC(10,2)" if is_postgres else "REAL"
    gst_type = "NUMERIC(5,2)" if is_postgres else "REAL"

    statements = [
        f"""
        CREATE TABLE IF NOT EXISTS tenants (
            id {uuid_type} PRIMARY KEY,
            name TEXT NOT NULL,
            slug TEXT NOT NULL UNIQUE,
            is_active BOOLEAN NOT NULL DEFAULT TRUE,
            created_at {dt_type} NOT NULL,
            updated_at {dt_type} NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS tenant_settings (
            id {uuid_type} PRIMARY KEY,
            tenant_id {uuid_type} NOT NULL UNIQUE,
            display_name TEXT NOT NULL,
            logo_url TEXT NOT NULL DEFAULT '',
            primary_color TEXT NOT NULL DEFAULT '#1B365D',
            timezone TEXT NOT NULL DEFAULT 'Asia/Kolkata'
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS profiles (
            id {uuid_type} PRIMARY KEY,
            name TEXT NOT NULL,
            id_number TEXT NULL,
            department TEXT NULL,
            phone_number TEXT NULL,
            role TEXT NOT NULL DEFAULT 'STUDENT',
            strike_count INTEGER NOT NULL DEFAULT 0,
            suspended_until {dt_type} NULL,
            tenant_id {uuid_type} NULL,
            canteen_id {uuid_type} NULL,
            avatar_url TEXT NULL,
            must_change_password BOOLEAN NOT NULL DEFAULT FALSE,
            guest_expires_at {dt_type} NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS canteens (
            id {uuid_type} PRIMARY KEY,
            tenant_id {uuid_type} NOT NULL,
            name TEXT NOT NULL,
            code TEXT NULL,
            is_active BOOLEAN NOT NULL DEFAULT TRUE
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS orders (
            id {uuid_type} PRIMARY KEY,
            tenant_id {uuid_type} NOT NULL,
            canteen_id {uuid_type} NOT NULL,
            user_id {uuid_type} NOT NULL,
            payment_id {uuid_type} NULL,
            payment_intent_id {uuid_type} NULL,
            payment_status TEXT NOT NULL DEFAULT 'PENDING',
            status TEXT NOT NULL DEFAULT 'PLACED',
            order_number INTEGER NOT NULL DEFAULT 1,
            pickup_time TEXT NOT NULL DEFAULT '12:00',
            requested_pickup_time {dt_type} NULL,
            estimated_prep_duration_minutes INTEGER DEFAULT 12,
            planned_prep_start_time {dt_type} NULL,
            target_ready_by_time {dt_type} NULL,
            preparation_started_at {dt_type} NULL,
            accepted_at {dt_type} NULL,
            ready_at {dt_type} NULL,
            collected_at {dt_type} NULL,
            otp_used_at {dt_type} NULL,
            idempotency_key {uuid_type} NULL UNIQUE,
            is_takeaway BOOLEAN DEFAULT FALSE,
            is_test BOOLEAN DEFAULT FALSE,
            total_tax_amount {num_type} NULL,
            cancellation_reason TEXT NULL,
            created_at {dt_type} NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS lunch_slot_configs (
            id {uuid_type} PRIMARY KEY,
            canteen_id {uuid_type} UNIQUE,
            tenant_id {uuid_type} NULL,
            service_start_time TEXT NOT NULL DEFAULT '12:00',
            service_end_time TEXT NOT NULL DEFAULT '14:00',
            slot_duration_minutes INTEGER NOT NULL DEFAULT 15,
            min_notice_minutes INTEGER NOT NULL DEFAULT 30,
            is_lunch_enabled BOOLEAN NOT NULL DEFAULT TRUE,
            is_sunday_closed BOOLEAN NOT NULL DEFAULT TRUE,
            disabled_slots {json_type} NOT NULL DEFAULT {json_list_default},
            slot_capacities {json_type} NOT NULL DEFAULT {json_default},
            custom_slots {json_type} NOT NULL DEFAULT {json_list_default},
            default_slot_capacity INTEGER NOT NULL DEFAULT 20,
            default_prep_time_minutes INTEGER DEFAULT 10,
            max_concurrent_orders INTEGER DEFAULT 15,
            order_cutoff_minutes INTEGER DEFAULT 15,
            kitchen_parallelism INTEGER NOT NULL DEFAULT 3,
            max_items_per_order INTEGER NOT NULL DEFAULT 5,
            slot_mode TEXT NOT NULL DEFAULT 'FIXED',
            created_at {dt_type} NULL,
            updated_at {dt_type} NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS canteen_tax_configs (
            id {uuid_type} PRIMARY KEY,
            tenant_id {uuid_type} NOT NULL,
            canteen_id {uuid_type} NOT NULL UNIQUE,
            gst_rate_percent {gst_type} NOT NULL DEFAULT 5.00,
            is_tax_inclusive BOOLEAN NOT NULL DEFAULT TRUE,
            gstin TEXT NULL,
            updated_at {dt_type} NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS canteen_daily_sequences (
            canteen_id {uuid_type} NOT NULL,
            seq_date {date_type} NOT NULL,
            last_value INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (canteen_id, seq_date)
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS inv_products (
            id {uuid_type} PRIMARY KEY,
            tenant_id {uuid_type} NOT NULL,
            canteen_id {uuid_type} NULL,
            product_name TEXT NOT NULL,
            category TEXT NULL,
            product_type TEXT NOT NULL DEFAULT 'PREPARED',
            sku TEXT NULL,
            purchase_price {num_type} NULL,
            selling_price {num_type} NOT NULL DEFAULT 0.00,
            current_stock INTEGER DEFAULT 0,
            min_stock INTEGER DEFAULT 0,
            expiry_date {date_type} NULL,
            created_at {dt_type} NOT NULL,
            updated_at {dt_type} NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS inv_transactions (
            id {uuid_type} PRIMARY KEY,
            tenant_id {uuid_type} NOT NULL,
            canteen_id {uuid_type} NULL,
            product_id {uuid_type} NOT NULL,
            transaction_type TEXT NOT NULL,
            quantity INTEGER NOT NULL,
            reference_id {uuid_type} NULL,
            notes TEXT NULL,
            created_by {uuid_type} NULL,
            created_at {dt_type} NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS inv_daily_food (
            id {uuid_type} PRIMARY KEY,
            tenant_id {uuid_type} NOT NULL,
            canteen_id {uuid_type} NULL,
            product_id {uuid_type} NOT NULL,
            record_date {date_type} NOT NULL,
            opening_quantity INTEGER NOT NULL DEFAULT 0,
            sold_quantity INTEGER NOT NULL DEFAULT 0,
            wasted_quantity INTEGER NOT NULL DEFAULT 0,
            created_by {uuid_type} NULL,
            created_at {dt_type} NULL,
            updated_at {dt_type} NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS menu_items (
            id {uuid_type} PRIMARY KEY,
            tenant_id {uuid_type} NOT NULL,
            canteen_id {uuid_type} NOT NULL,
            name TEXT NOT NULL,
            short_description TEXT NULL,
            veg_non_veg TEXT NOT NULL DEFAULT 'VEG',
            is_sold_out BOOLEAN NOT NULL DEFAULT FALSE,
            price {num_type} NOT NULL DEFAULT 0,
            prep_time_minutes INTEGER DEFAULT 10,
            category TEXT DEFAULT 'Meals',
            gst_rate_percent {gst_type} NULL,
            hsn_code TEXT DEFAULT '996331',
            is_special BOOLEAN NOT NULL DEFAULT FALSE,
            special_tag TEXT NULL,
            special_expires_at {dt_type} NULL,
            inv_product_id {uuid_type} NULL,
            created_at {dt_type} NOT NULL,
            updated_at {dt_type} NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS order_items (
            id {uuid_type} PRIMARY KEY,
            order_id {uuid_type} NOT NULL,
            menu_item_id {uuid_type} NOT NULL,
            quantity INTEGER NOT NULL,
            unit_price {num_type} NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS order_otp_challenges (
            id {uuid_type} PRIMARY KEY,
            order_id {uuid_type} NOT NULL,
            user_id {uuid_type} NOT NULL,
            tenant_id {uuid_type} NOT NULL,
            canteen_id {uuid_type} NOT NULL,
            otp_hash TEXT NULL,
            created_at {dt_type} NOT NULL,
            expires_at {dt_type} NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            max_attempts INTEGER NOT NULL DEFAULT 5,
            resend_available_at {dt_type} NOT NULL,
            status TEXT NOT NULL DEFAULT 'ACTIVE',
            verified_at {dt_type} NULL,
            verified_by {uuid_type} NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS item_reviews (
            id {uuid_type} PRIMARY KEY,
            tenant_id {uuid_type} NOT NULL,
            order_id {uuid_type} NOT NULL,
            menu_item_id {uuid_type} NOT NULL,
            user_id {uuid_type} NOT NULL,
            rating INTEGER NOT NULL,
            feedback_text TEXT NULL,
            admin_reply TEXT NULL,
            created_at {dt_type} NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS user_favorites (
            id {uuid_type} PRIMARY KEY,
            tenant_id {uuid_type} NOT NULL,
            user_id {uuid_type} NOT NULL,
            canteen_id {uuid_type} NOT NULL,
            favorite_type TEXT NOT NULL,
            menu_item_id {uuid_type} NULL,
            preset_name TEXT NULL,
            preset_items {json_type} NULL,
            created_at {dt_type} NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS user_devices (
            id {uuid_type} PRIMARY KEY,
            tenant_id {uuid_type} NOT NULL,
            user_id {uuid_type} NOT NULL,
            push_token TEXT NOT NULL UNIQUE,
            platform TEXT NOT NULL,
            is_active BOOLEAN NOT NULL DEFAULT TRUE,
            updated_at {dt_type} NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS user_notifications (
            id TEXT PRIMARY KEY,
            user_id {uuid_type} NOT NULL,
            order_id {uuid_type} NULL,
            order_number INTEGER NULL,
            status TEXT NOT NULL,
            title TEXT NOT NULL,
            message TEXT NOT NULL,
            read BOOLEAN NOT NULL DEFAULT FALSE,
            created_at {dt_type} NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS strike_audit (
            id {uuid_type} PRIMARY KEY,
            tenant_id {uuid_type} NOT NULL,
            actor_id {uuid_type} NOT NULL,
            student_id {uuid_type} NOT NULL,
            order_id {uuid_type} NULL,
            action TEXT NOT NULL,
            strikes_before INTEGER NULL,
            strikes_after INTEGER NULL,
            suspended_until_after {dt_type} NULL,
            created_at {dt_type} NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS admin_provisioning_audit_log (
            id {uuid_type} PRIMARY KEY,
            tenant_id {uuid_type} NOT NULL,
            actor_id {uuid_type} NULL,
            target_user_id {uuid_type} NULL,
            canteen_id {uuid_type} NULL,
            action TEXT NOT NULL,
            target_role TEXT NULL,
            ip_address {inet_type} NULL,
            metadata {json_type} NOT NULL DEFAULT {json_default},
            created_at {dt_type} NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS order_security_audit_log (
            id {uuid_type} PRIMARY KEY,
            tenant_id {uuid_type} NOT NULL,
            canteen_id {uuid_type} NOT NULL,
            order_id {uuid_type} NOT NULL,
            actor_id {uuid_type} NOT NULL,
            action_type TEXT NOT NULL,
            attempt_count INTEGER NOT NULL DEFAULT 0,
            ip_address {inet_type} NULL,
            metadata {json_type} NOT NULL DEFAULT {json_default},
            created_at {dt_type} NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS order_delay_logs (
            id {uuid_type} PRIMARY KEY,
            tenant_id {uuid_type} NOT NULL,
            canteen_id {uuid_type} NOT NULL,
            slot_label TEXT NOT NULL,
            delay_minutes INTEGER NOT NULL CHECK (delay_minutes > 0 AND delay_minutes <= 120),
            reason TEXT NOT NULL CHECK (length(trim(reason)) >= 3),
            affected_orders_count INTEGER NOT NULL DEFAULT 0,
            broadcast_by {uuid_type} NOT NULL,
            created_at {dt_type} NOT NULL
        )
        """,
    ]
    if is_postgres:
        statements = [
            "CREATE SCHEMA IF NOT EXISTS auth",
            "CREATE TABLE IF NOT EXISTS auth.users (id UUID PRIMARY KEY, email TEXT)",
            *statements,
        ]
    return statements


class FakeSupabaseGateway:
    def __init__(self, *, existing_emails: set[str] | None = None) -> None:
        self.existing_emails = existing_emails or set()
        self.created_users: list[dict] = []
        self.deleted_user_ids: list[uuid.UUID] = []
        self.revoked_user_ids: list[uuid.UUID] = []

    def create_user(self, *, email: str, password: str, name: str) -> uuid.UUID:
        if email in self.existing_emails:
            raise EmailExistsException(email)
        self.existing_emails.add(email)
        uid = uuid.uuid4()
        self.created_users.append({"id": uid, "email": email, "name": name})
        return uid

    def delete_user(self, user_id: uuid.UUID) -> None:
        self.deleted_user_ids.append(user_id)

    def revoke_sessions_for_users(self, user_ids: list[uuid.UUID]) -> None:
        self.revoked_user_ids.extend(user_ids)


def _make_supabase_jwt(user_id: uuid.UUID, email: str = "root@skiptray.com") -> str:
    now = datetime.now(tz=dt_timezone.utc)
    payload = {
        "sub": str(user_id),
        "email": email,
        "aud": "authenticated",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=30)).timestamp()),
    }
    return jwt.encode(payload, TEST_JWT_SECRET, algorithm="HS256")


@override_settings(SUPABASE_JWT_SECRET=TEST_JWT_SECRET, SUPABASE_URL="", SECURE_SSL_REDIRECT=False)
class SuperAdminControlPlaneV1Tests(APITestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with connection.cursor() as cursor:
            for ddl in _build_ddl_statements(connection.vendor == "postgresql"):
                cursor.execute(ddl)

    @classmethod
    def tearDownClass(cls):
        with connection.cursor() as cursor:
            if connection.vendor == "postgresql":
                cursor.execute("DROP TABLE IF EXISTS auth.users")
            for table in (
                "order_delay_logs",
                "order_security_audit_log",
                "admin_provisioning_audit_log",
                "orders",
                "canteens",
                "profiles",
                "tenant_settings",
                "tenants",
            ):
                cursor.execute(f"DROP TABLE IF EXISTS {table}")
        super().tearDownClass()

    def setUp(self):
        self.super_admin_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=self.super_admin_id,
            name="Platform Root",
            role="SUPER_ADMIN",
        )
        self.super_token = _make_supabase_jwt(self.super_admin_id, "super@skiptray.com")

        self.uni_admin_id = uuid.uuid4()
        self.tenant = PublicTenant.objects.create(
            id=uuid.uuid4(),
            name="Anna University",
            slug="anna-univ",
            is_active=True,
        )
        PublicTenantSettings.objects.create(
            id=uuid.uuid4(),
            tenant=self.tenant,
            display_name="Anna Univ Dining",
            logo_url="https://cdn.skiptray.com/anna.png",
            primary_color="#4F46E5",
            timezone="Asia/Kolkata",
        )
        PublicProfile.objects.create(
            id=self.uni_admin_id,
            name="Uni Admin",
            role="UNI_ADMIN",
            tenant_id=self.tenant.id,
            must_change_password=True,
        )
        self.uni_token = _make_supabase_jwt(self.uni_admin_id, "admin@annauniv.edu")

    def tearDown(self):
        PublicOrderSecurityAuditLog.objects.all().delete()
        PublicAdminProvisioningAuditLog.objects.all().delete()
        PublicOrder.objects.all().delete()
        PublicCanteen.objects.all().delete()
        PublicProfile.objects.all().delete()
        PublicTenantSettings.objects.all().delete()
        PublicTenant.objects.all().delete()

    def _auth(self, token: str) -> None:
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

    def test_auth_and_super_admin_rbac_gate(self):
        # Unauthenticated -> 401
        resp = self.client.get("/api/v1/accounts/me")
        self.assertEqual(resp.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(resp.data["code"], "UNAUTHORIZED")

        # UNI_ADMIN -> /accounts/me resolves tenant_slug from user.tenant_id; platform metrics -> 403
        self._auth(self.uni_token)
        me_uni = self.client.get("/api/v1/accounts/me")
        self.assertEqual(me_uni.status_code, status.HTTP_200_OK)
        self.assertEqual(me_uni.data["tenant_slug"], "anna-univ")

        resp = self.client.get("/api/v1/platform/metrics")
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(resp.data["code"], "FORBIDDEN")

        # SUPER_ADMIN -> 200
        self._auth(self.super_token)
        resp = self.client.get("/api/v1/accounts/me")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["role"], "SUPER_ADMIN")
        self.assertIsNone(resp.data["tenant_slug"])
        self.assertIn("Content-Security-Policy", resp)
        self.assertIn("Permissions-Policy", resp)

    def test_create_tenant_validation_conflict_and_audit(self):
        self._auth(self.super_token)

        # Invalid slug regex
        bad = self.client.post(
            "/api/v1/tenants/",
            {
                "name": "Bad Slug Univ",
                "slug": "AB",
                "display_name": "Bad",
                "primary_color": "#4F46E5",
                "timezone": "Asia/Kolkata",
            },
            format="json",
        )
        self.assertEqual(bad.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(bad.data["code"], "INVALID_SLUG")

        # Duplicate slug -> 409 SLUG_EXISTS
        dup = self.client.post(
            "/api/v1/tenants/",
            {
                "name": "Duplicate Anna",
                "slug": "anna-univ",
                "display_name": "Dup",
                "primary_color": "#4F46E5",
                "timezone": "Asia/Kolkata",
            },
            format="json",
        )
        self.assertEqual(dup.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(dup.data["code"], "SLUG_EXISTS")

        # Valid creation
        ok = self.client.post(
            "/api/v1/tenants/",
            {
                "name": "IIT Madras",
                "slug": "iit-madras",
                "display_name": "IITM Dining",
                "logo_url": "https://cdn.skiptray.com/iitm.png",
                "primary_color": "#1e40af",
                "timezone": "Asia/Kolkata",
            },
            format="json",
        )
        self.assertEqual(ok.status_code, status.HTTP_201_CREATED)
        self.assertEqual(ok.data["settings"]["primary_color"], "#1E40AF")
        self.assertTrue(
            PublicAdminProvisioningAuditLog.objects.filter(
                tenant_id=ok.data["id"],
                action="TENANT_CREATED",
            ).exists()
        )

    def test_update_tenant_settings_override(self):
        self._auth(self.super_token)

        bad_tz = self.client.put(
            f"/api/v1/tenants/{self.tenant.id}/settings",
            {
                "display_name": "Anna Updated",
                "primary_color": "#4F46E5",
                "timezone": "Mars/Olympus",
            },
            format="json",
        )
        self.assertEqual(bad_tz.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(bad_tz.data["code"], "INVALID_TIMEZONE")

        ok = self.client.put(
            f"/api/v1/tenants/{self.tenant.id}/settings",
            {
                "display_name": "Anna Updated",
                "logo_url": "",
                "primary_color": "#0F172A",
                "timezone": "UTC",
            },
            format="json",
        )
        self.assertEqual(ok.status_code, status.HTTP_200_OK)
        self.assertEqual(ok.data["settings"]["display_name"], "Anna Updated")
        self.assertTrue(
            PublicAdminProvisioningAuditLog.objects.filter(
                tenant_id=self.tenant.id,
                action="TENANT_SETTINGS_UPDATED",
            ).exists()
        )

    def test_toggle_tenant_status_revokes_sessions(self):
        self._auth(self.super_token)
        gateway = FakeSupabaseGateway()

        with patch("interface.v1.views.build_use_cases") as mock_builder:
            from interface.v1.container import build_use_cases

            mock_builder.return_value = build_use_cases(auth_gateway=gateway)
            resp = self.client.patch(
                f"/api/v1/tenants/{self.tenant.id}/status",
                {"is_active": False},
                format="json",
            )

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertFalse(resp.data["is_active"])
        self.assertIn(self.uni_admin_id, gateway.revoked_user_ids)
        self.assertNotIn(self.super_admin_id, gateway.revoked_user_ids)
        self.assertTrue(
            PublicAdminProvisioningAuditLog.objects.filter(
                tenant_id=self.tenant.id,
                action="TENANT_STATUS_TOGGLED",
            ).exists()
        )

    def test_delete_tenant_cascade_guard_and_teardown(self):
        self._auth(self.super_token)
        canteen = PublicCanteen.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            name="Main Canteen",
            is_active=True,
        )
        active_order = PublicOrder.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=canteen.id,
            user_id=self.uni_admin_id,
            status="PREPARING",
            created_at="2026-12-01T08:00:00Z",
        )

        # Blocked by active order -> 409 ACTIVE_ORDERS_EXIST
        blocked = self.client.delete(f"/api/v1/tenants/{self.tenant.id}")
        self.assertEqual(blocked.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(blocked.data["code"], "ACTIVE_ORDERS_EXIST")
        self.assertEqual(blocked.data["active_count"], 1)

        # Mark order collected -> cascade delete succeeds -> 204
        PublicOrder.objects.filter(id=active_order.id).update(status="COLLECTED")
        gateway = FakeSupabaseGateway()
        with patch("interface.v1.views.build_use_cases") as mock_builder:
            from interface.v1.container import build_use_cases

            mock_builder.return_value = build_use_cases(auth_gateway=gateway)
            deleted = self.client.delete(f"/api/v1/tenants/{self.tenant.id}")

        self.assertEqual(deleted.status_code, status.HTTP_204_NO_CONTENT)
        self.assertFalse(PublicTenant.objects.filter(id=self.tenant.id).exists())
        self.assertFalse(PublicCanteen.objects.filter(id=canteen.id).exists())
        self.assertIn(self.uni_admin_id, gateway.deleted_user_ids)
        self.assertTrue(PublicProfile.objects.filter(id=self.super_admin_id).exists())

    def test_provision_uni_admin_and_list(self):
        self._auth(self.super_token)
        gateway = FakeSupabaseGateway(existing_emails={"taken@annauniv.edu"})

        with patch("interface.v1.views.build_use_cases") as mock_builder:
            from interface.v1.container import build_use_cases

            mock_builder.return_value = build_use_cases(auth_gateway=gateway)

            dup = self.client.post(
                "/api/v1/accounts/provision-uni-admin",
                {
                    "tenant_id": str(self.tenant.id),
                    "name": "Taken User",
                    "email": "taken@annauniv.edu",
                    "password": "TempPassword123!",
                },
                format="json",
            )
            self.assertEqual(dup.status_code, status.HTTP_409_CONFLICT)
            self.assertEqual(dup.data["code"], "EMAIL_EXISTS")

            ok = self.client.post(
                "/api/v1/accounts/provision-uni-admin",
                {
                    "tenant_id": str(self.tenant.id),
                    "name": "Dean Dining",
                    "email": "dean@annauniv.edu",
                    "password": "TempPassword123!",
                },
                format="json",
            )
            self.assertEqual(ok.status_code, status.HTTP_201_CREATED)
            self.assertEqual(ok.data["role"], "UNI_ADMIN")
            self.assertTrue(ok.data["must_change_password"])

        listed = self.client.get(f"/api/v1/accounts/uni-admins?tenant_id={self.tenant.id}")
        self.assertEqual(listed.status_code, status.HTTP_200_OK)
        self.assertEqual(listed.data["count"], 2)
        self.assertEqual(len(listed.data["results"]), 2)

    def test_metrics_tenants_and_audit_endpoints(self):
        self._auth(self.super_token)
        canteen = PublicCanteen.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            name="North Canteen",
            is_active=True,
        )
        PublicOrderSecurityAuditLog.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=canteen.id,
            order_id=uuid.uuid4(),
            actor_id=self.uni_admin_id,
            action_type="OTP_LOCKED",
            attempt_count=5,
        )

        metrics = self.client.get("/api/v1/platform/metrics")
        self.assertEqual(metrics.status_code, status.HTTP_200_OK)
        self.assertEqual(metrics.data["total_tenants"], 1)
        self.assertEqual(metrics.data["total_canteens"], 1)

        tenants = self.client.get("/api/v1/tenants/?q=anna&is_active=true")
        self.assertEqual(tenants.status_code, status.HTTP_200_OK)
        self.assertEqual(tenants.data["count"], 1)

        sec_audit = self.client.get(f"/api/v1/audit/security?tenant_id={self.tenant.id}&action_type=OTP_LOCKED")
        self.assertEqual(sec_audit.status_code, status.HTTP_200_OK)
        self.assertEqual(sec_audit.data["count"], 1)

    def test_robots_sitemap_and_issuer_pinning(self):
        robots = self.client.get("/robots.txt")
        self.assertEqual(robots.status_code, status.HTTP_200_OK)
        self.assertIn(b"Disallow: /api/", robots.content)

        sitemap = self.client.get("/sitemap.xml")
        self.assertEqual(sitemap.status_code, status.HTTP_200_OK)
        self.assertIn(b"<urlset", sitemap.content)

        with override_settings(SUPABASE_URL="https://proj.supabase.co"):
            self._auth(self.super_token)
            rejected = self.client.get("/api/v1/accounts/me")
            self.assertEqual(rejected.status_code, status.HTTP_401_UNAUTHORIZED)
