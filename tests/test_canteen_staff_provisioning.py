"""Tests for CAW-06 (Canteen Staff provisioning/email listing) and CAM-07 (cross-canteen isolation)."""

from __future__ import annotations

import uuid
from decimal import Decimal
from unittest.mock import patch

from django.db import connection
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from domain.accounts.policies import validate_password_strength
from domain.common.exceptions import EmailExistsException
from infrastructure.persistence.models import (
    PublicAdminProvisioningAuditLog,
    PublicCanteen,
    PublicMenuItem,
    PublicProfile,
    PublicTenant,
    PublicTenantSettings,
)
from interface.v1.tests import (
    TEST_JWT_SECRET,
    _build_ddl_statements,
    _make_supabase_jwt,
)


class _StaffFakeAuthGateway:
    def __init__(self) -> None:
        self.created: list[dict] = []
        self.deleted: list[uuid.UUID] = []
        self.emails: set[str] = set()

    def create_user(self, *, email: str, password: str, name: str) -> uuid.UUID:
        norm = email.strip().lower()
        if norm in self.emails:
            raise EmailExistsException(norm)
        self.emails.add(norm)
        uid = uuid.uuid4()
        self.created.append({"id": uid, "email": norm, "password": password, "name": name})
        return uid

    def delete_user(self, user_id: uuid.UUID) -> None:
        self.deleted.append(user_id)

    def update_user_password(self, *, user_id: uuid.UUID, new_password: str) -> None:
        return None

    def revoke_sessions_for_users(self, user_ids: list[uuid.UUID]) -> None:
        return None


@override_settings(SUPABASE_JWT_SECRET=TEST_JWT_SECRET, SUPABASE_URL="", SECURE_SSL_REDIRECT=False)
class CanteenStaffProvisioningAndIsolationTests(APITestCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        with connection.cursor() as cursor:
            for ddl in _build_ddl_statements(connection.vendor == "postgresql"):
                cursor.execute(ddl)

    @classmethod
    def tearDownClass(cls) -> None:
        with connection.cursor() as cursor:
            if connection.vendor == "postgresql":
                cursor.execute("DROP TABLE IF EXISTS auth.users")
            for table in (
                "order_delay_logs",
                "order_security_audit_log",
                "admin_provisioning_audit_log",
                "strike_audit",
                "user_notifications",
                "user_devices",
                "user_favorites",
                "item_reviews",
                "order_otp_challenges",
                "order_items",
                "menu_items",
                "inv_daily_food",
                "inv_transactions",
                "inv_products",
                "canteen_daily_sequences",
                "canteen_tax_configs",
                "lunch_slot_configs",
                "orders",
                "canteens",
                "profiles",
                "tenant_settings",
                "tenants",
            ):
                cursor.execute(f"DROP TABLE IF EXISTS {table}")
        super().tearDownClass()

    def setUp(self) -> None:
        self.gateway = _StaffFakeAuthGateway()
        self.tenant = PublicTenant.objects.create(
            id=uuid.uuid4(),
            name="Test Campus",
            slug="test-campus",
            is_active=True,
        )
        PublicTenantSettings.objects.create(
            id=uuid.uuid4(),
            tenant=self.tenant,
            display_name="Test Campus",
        )
        self.canteen_a = PublicCanteen.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            name="Canteen A",
            is_active=True,
        )
        self.canteen_b = PublicCanteen.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            name="Canteen B",
            is_active=True,
        )

        self.admin_a_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=self.admin_a_id,
            name="Canteen A Admin",
            role="CANTEEN_ADMIN",
            tenant_id=self.tenant.id,
            canteen_id=self.canteen_a.id,
            must_change_password=False,
        )
        self.admin_a_token = _make_supabase_jwt(self.admin_a_id, "cadmin-a@test.edu")

        self.admin_b_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=self.admin_b_id,
            name="Canteen B Admin",
            role="CANTEEN_ADMIN",
            tenant_id=self.tenant.id,
            canteen_id=self.canteen_b.id,
            must_change_password=False,
        )
        self.admin_b_token = _make_supabase_jwt(self.admin_b_id, "cadmin-b@test.edu")

    def _auth(self, token: str) -> None:
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

    def test_caw06_server_generated_temp_password_and_email_persisted_on_list(self) -> None:
        self._auth(self.admin_a_token)
        with patch("interface.v1.views.build_use_cases") as mock_build:
            from interface.v1.container import build_use_cases as real_build

            mock_build.side_effect = lambda **kw: real_build(auth_gateway=self.gateway, **kw)

            # 1. Omitted password -> server generates strong temporary_password
            r_omitted = self.client.post(
                "/api/v1/accounts/provision-staff",
                {"name": "Ramesh Counter", "email": "ramesh@test.edu", "id_number": "STF-101"},
                format="json",
            )
            self.assertEqual(r_omitted.status_code, status.HTTP_201_CREATED, msg=r_omitted.data)
            self.assertEqual(r_omitted.data["role"], "STAFF")
            self.assertEqual(r_omitted.data["email"], "ramesh@test.edu")
            self.assertEqual(r_omitted.data["id_number"], "STF-101")
            self.assertTrue(r_omitted.data["must_change_password"])
            self.assertIn("temporary_password", r_omitted.data)
            validate_password_strength(r_omitted.data["temporary_password"])

            # Verify password forwarded to Supabase Auth matches returned temporary_password
            self.assertEqual(self.gateway.created[0]["password"], r_omitted.data["temporary_password"])
            self.assertIsNotNone(
                PublicAdminProvisioningAuditLog.objects.filter(
                    tenant_id=self.tenant.id,
                    canteen_id=self.canteen_a.id,
                    target_user_id=uuid.UUID(str(r_omitted.data["id"])),
                    action="STAFF_PROVISIONED",
                ).first()
            )

            # 2. Blank / null password also generates temporary_password; short explicit < 8 rejects
            r_blank = self.client.post(
                "/api/v1/accounts/provision-staff",
                {"name": "Sita Counter", "email": "sita@test.edu", "password": ""},
                format="json",
            )
            self.assertEqual(r_blank.status_code, status.HTTP_201_CREATED, msg=r_blank.data)
            self.assertIn("temporary_password", r_blank.data)

            r_short = self.client.post(
                "/api/v1/accounts/provision-staff",
                {"name": "Short Pass", "email": "short@test.edu", "password": "abc"},
                format="json",
            )
            self.assertEqual(r_short.status_code, status.HTTP_400_BAD_REQUEST)

            # 3. Backwards-compatible explicit password still works
            r_explicit = self.client.post(
                "/api/v1/accounts/provision-staff",
                {
                    "name": "Explicit Staff",
                    "email": "explicit@test.edu",
                    "password": "ExplicitPassword#99",
                },
                format="json",
            )
            self.assertEqual(r_explicit.status_code, status.HTTP_201_CREATED)
            self.assertNotIn("temporary_password", r_explicit.data)

            # 4. Duplicate email rejected cleanly without leaking password
            r_dup = self.client.post(
                "/api/v1/accounts/provision-staff",
                {"name": "Dup", "email": "ramesh@test.edu"},
                format="json",
            )
            self.assertEqual(r_dup.status_code, status.HTTP_409_CONFLICT)
            self.assertNotIn("temporary_password", r_dup.data)

        # 5. GET /api/v1/accounts/staff returns resolved emails and NEVER returns temporary_password
        email_map = {str(item["id"]): item["email"] for item in self.gateway.created}
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                for uid, mail in email_map.items():
                    cursor.execute("INSERT INTO auth.users (id, email) VALUES (%s, %s)", [uid, mail])
            r_list = self.client.get("/api/v1/accounts/staff")
        else:
            with patch(
                "infrastructure.persistence.repositories._fetch_auth_emails",
                return_value=email_map,
            ):
                r_list = self.client.get("/api/v1/accounts/staff")

        self.assertEqual(r_list.status_code, status.HTTP_200_OK)
        self.assertEqual(len(r_list.data["results"]), 3)
        emails_returned = {row["email"] for row in r_list.data["results"]}
        self.assertEqual(emails_returned, {"ramesh@test.edu", "sita@test.edu", "explicit@test.edu"})
        for row in r_list.data["results"]:
            self.assertNotIn("temporary_password", row)

    def test_cam07_cross_canteen_isolation_for_staff_and_menu(self) -> None:
        staff_b_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=staff_b_id,
            name="Canteen B Staff",
            role="STAFF",
            tenant_id=self.tenant.id,
            canteen_id=self.canteen_b.id,
            must_change_password=False,
        )
        PublicMenuItem.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen_b.id,
            name="Secret B Item",
            veg_non_veg="VEG",
            price=Decimal("40.00"),
            category="Snacks",
        )

        # Canteen A Admin listing /accounts/staff sees 0 Canteen B staff
        self._auth(self.admin_a_token)
        staff_a = self.client.get("/api/v1/accounts/staff")
        self.assertEqual(staff_a.status_code, status.HTTP_200_OK)
        self.assertEqual(len(staff_a.data["results"]), 0)

        # Canteen A Admin cannot access or modify Canteen B menu
        menu_b = self.client.get(f"/api/v1/canteens/{self.canteen_b.id}/items/")
        self.assertEqual(menu_b.status_code, status.HTTP_403_FORBIDDEN)

        # STAFF role cannot call provision-staff or list staff (403)
        self._auth(_make_supabase_jwt(staff_b_id, "staff-b@test.edu"))
        self.assertEqual(
            self.client.post(
                "/api/v1/accounts/provision-staff",
                {"name": "Unauth", "email": "unauth@test.edu"},
                format="json",
            ).status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(self.client.get("/api/v1/accounts/staff").status_code, status.HTTP_403_FORBIDDEN)
