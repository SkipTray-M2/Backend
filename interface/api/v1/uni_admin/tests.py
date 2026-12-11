"""Tests for PRD 4B University Governance Backend (/api/v1/)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone as dt_timezone
from unittest.mock import patch
import uuid

from django.db import connection
from django.test import override_settings
import jwt
from rest_framework import status
from rest_framework.test import APITestCase

from domain.common.exceptions import InvalidColorFormatException, ValidationDomainException
from domain.tenants.settings_vo import TenantSettingsVO
from infrastructure.persistence.models import (
    PublicAdminProvisioningAuditLog,
    PublicCanteen,
    PublicCanteenTaxConfig,
    PublicLunchSlotConfig,
    PublicMenuItem,
    PublicOrder,
    PublicOrderItem,
    PublicOrderSecurityAuditLog,
    PublicProfile,
    PublicStrikeAudit,
    PublicTenant,
    PublicTenantSettings,
)
from interface.v1.tests import _build_ddl_statements

TEST_JWT_SECRET = "test-only-hs256-secret-32-bytes-minimum!"


def _make_jwt(user_id: uuid.UUID, email: str) -> str:
    now = datetime.now(dt_timezone.utc)
    payload = {
        "sub": str(user_id),
        "email": email,
        "aud": "authenticated",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=30)).timestamp()),
    }
    return jwt.encode(payload, TEST_JWT_SECRET, algorithm="HS256")


def _uni_ddl_statements(is_postgres: bool) -> list[str]:
    uuid_type = "UUID" if is_postgres else "TEXT"
    dt_type = "TIMESTAMPTZ" if is_postgres else "TEXT"
    json_type = "JSONB" if is_postgres else "TEXT"
    arr_default = "'[]'::jsonb" if is_postgres else "'[]'"
    obj_default = "'{}'::jsonb" if is_postgres else "'{}'"
    return [
        f"""
        CREATE TABLE IF NOT EXISTS lunch_slot_configs (
            id {uuid_type} PRIMARY KEY,
            tenant_id {uuid_type} NULL,
            canteen_id {uuid_type} NOT NULL UNIQUE,
            service_start_time TEXT NOT NULL DEFAULT '12:00',
            service_end_time TEXT NOT NULL DEFAULT '14:00',
            slot_duration_minutes INTEGER NOT NULL DEFAULT 15,
            min_notice_minutes INTEGER NOT NULL DEFAULT 30,
            is_lunch_enabled BOOLEAN NOT NULL DEFAULT TRUE,
            is_sunday_closed BOOLEAN NOT NULL DEFAULT TRUE,
            disabled_slots {json_type} NOT NULL DEFAULT {arr_default},
            slot_capacities {json_type} NOT NULL DEFAULT {obj_default},
            custom_slots {json_type} NOT NULL DEFAULT {arr_default},
            default_slot_capacity INTEGER NOT NULL DEFAULT 20,
            default_prep_time_minutes INTEGER NULL DEFAULT 10,
            max_concurrent_orders INTEGER NULL DEFAULT 15,
            order_cutoff_minutes INTEGER NULL DEFAULT 15,
            kitchen_parallelism INTEGER NOT NULL DEFAULT 3,
            max_items_per_order INTEGER NOT NULL DEFAULT 5,
            slot_mode TEXT NOT NULL DEFAULT 'FIXED',
            created_at {dt_type} NOT NULL,
            updated_at {dt_type} NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS canteen_tax_configs (
            id {uuid_type} PRIMARY KEY,
            tenant_id {uuid_type} NOT NULL,
            canteen_id {uuid_type} NOT NULL UNIQUE,
            gst_rate_percent NUMERIC(5,2) NOT NULL DEFAULT 5.00,
            gstin TEXT NOT NULL DEFAULT '',
            is_tax_inclusive BOOLEAN NOT NULL DEFAULT TRUE,
            updated_at {dt_type} NOT NULL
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
    ]


@override_settings(SUPABASE_JWT_SECRET=TEST_JWT_SECRET, SUPABASE_URL="", SECURE_SSL_REDIRECT=False)
class UniversityGovernancePRD4BTests(APITestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        is_postgres = connection.vendor == "postgresql"
        with connection.cursor() as cursor:
            for stmt in _build_ddl_statements(is_postgres) + _uni_ddl_statements(is_postgres):
                cursor.execute(stmt)

    def setUp(self):
        now = datetime.now(dt_timezone.utc)
        self.tenant = PublicTenant.objects.create(
            id=uuid.uuid4(),
            name="Anna University",
            slug="anna-univ",
            is_active=True,
            created_at=now,
            updated_at=now,
        )
        PublicTenantSettings.objects.create(
            id=uuid.uuid4(),
            tenant=self.tenant,
            display_name="Anna Univ Dining",
        )
        self.default_tenant = PublicTenant.objects.create(
            id=uuid.uuid4(),
            name="System Default",
            slug="default",
            is_active=True,
            created_at=now,
            updated_at=now,
        )
        PublicTenantSettings.objects.create(
            id=uuid.uuid4(),
            tenant=self.default_tenant,
            display_name="Default Dining",
        )
        self.other_tenant = PublicTenant.objects.create(
            id=uuid.uuid4(),
            name="IIT Madras",
            slug="iitm",
            is_active=True,
            created_at=now,
            updated_at=now,
        )
        PublicTenantSettings.objects.create(
            id=uuid.uuid4(),
            tenant=self.other_tenant,
            display_name="IITM Dining",
        )

        self.uni_admin_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=self.uni_admin_id,
            name="Anna Uni Admin",
            role="UNI_ADMIN",
            tenant_id=self.tenant.id,
            must_change_password=False,
        )
        self.student_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=self.student_id,
            name="Aarav Student",
            id_number="REG001",
            role="STUDENT",
            tenant_id=self.tenant.id,
            strike_count=3,
            suspended_until=now + timedelta(days=5),
        )
        self.other_student_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=self.other_student_id,
            name="Other Student",
            id_number="REG999",
            role="STUDENT",
            tenant_id=self.other_tenant.id,
            strike_count=2,
        )

        self.uni_token = _make_jwt(self.uni_admin_id, "uniadmin@anna.edu")
        self.student_token = _make_jwt(self.student_id, "aarav@anna.edu")

    def _auth(self, token: str, tenant_slug: str | None = "anna-univ") -> dict[str, str]:
        headers = {"HTTP_AUTHORIZATION": f"Bearer {token}"}
        if tenant_slug is not None:
            headers["HTTP_X_TENANT_SLUG"] = tenant_slug
        return headers

    def test_settings_vo_validation_rules(self):
        vo = TenantSettingsVO(display_name="Campus Portal")
        self.assertEqual(vo.timezone, "Asia/Kolkata")
        self.assertEqual(vo.primary_color, "#1B365D")

        with self.assertRaises(ValidationDomainException):
            TenantSettingsVO(display_name="X" * 121)
        with self.assertRaises(InvalidColorFormatException):
            TenantSettingsVO(display_name="Valid", primary_color="red")
        with self.assertRaises(ValidationDomainException):
            TenantSettingsVO(display_name="Valid", timezone="Mars/Olympus")

    def test_tenant_settings_update_and_audit(self):
        resp = self.client.put(
            "/api/v1/tenants/current/settings",
            {
                "display_name": "Anna Campus Dining",
                "logo_url": "https://cdn.skiptray.com/anna.png",
                "primary_color": "#4f46e5",
                "timezone": "Asia/Kolkata",
            },
            format="json",
            **self._auth(self.uni_token),
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["settings"]["primary_color"], "#4F46E5")
        self.assertTrue(
            PublicAdminProvisioningAuditLog.objects.filter(
                tenant_id=self.tenant.id,
                action="TENANT_SETTINGS_UPDATED",
            ).exists()
        )

        # Cross-tenant actor rejected
        cross_resp = self.client.put(
            "/api/v1/tenants/current/settings",
            {"display_name": "Hacked"},
            format="json",
            **self._auth(self.uni_token, tenant_slug="iitm"),
        )
        self.assertEqual(cross_resp.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(cross_resp.data["code"], "TENANT_ACCESS_DENIED")

    def test_canteen_create_defaults_and_safe_delete_guard(self):
        create_resp = self.client.post(
            "/api/v1/canteens/",
            {"name": "Central Mess", "code": "CM01"},
            format="json",
            **self._auth(self.uni_token),
        )
        self.assertEqual(create_resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(create_resp.data["code"], "CM01")
        canteen_id = uuid.UUID(str(create_resp.data["id"]))
        self.assertTrue(PublicLunchSlotConfig.objects.filter(canteen_id=canteen_id).exists())
        self.assertTrue(PublicCanteenTaxConfig.objects.filter(canteen_id=canteen_id).exists())

        list_resp = self.client.get("/api/v1/canteens/", **self._auth(self.uni_token))
        self.assertEqual(list_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(list_resp.data["results"]), 1)
        self.assertEqual(list_resp.data["results"][0]["code"], "CM01")

        # Active order blocks deletion with 409 ACTIVE_ORDERS_EXIST
        order_id = uuid.uuid4()
        PublicOrder.objects.create(
            id=order_id,
            tenant_id=self.tenant.id,
            canteen_id=canteen_id,
            user_id=self.student_id,
            status="PLACED",
            created_at=datetime.now(dt_timezone.utc),
        )
        blocked_del = self.client.delete(
            f"/api/v1/canteens/{canteen_id}",
            **self._auth(self.uni_token),
        )
        self.assertEqual(blocked_del.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(blocked_del.data["code"], "ACTIVE_ORDERS_EXIST")
        self.assertEqual(blocked_del.data["active_count"], 1)

        # Completing order allows deletion (even with historical order_items + menu_items)
        menu_item = PublicMenuItem.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=canteen_id,
            name="Idli Plate",
            price="40.00",
        )
        PublicOrderItem.objects.create(
            id=uuid.uuid4(),
            order_id=order_id,
            menu_item_id=menu_item.id,
            quantity=2,
            unit_price="40.00",
        )
        canteen_admin_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=canteen_admin_id,
            name="Canteen Mgr",
            role="CANTEEN_ADMIN",
            tenant_id=self.tenant.id,
            canteen_id=canteen_id,
        )
        staff_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=staff_id,
            name="Counter Staff",
            role="STAFF",
            tenant_id=self.tenant.id,
            canteen_id=canteen_id,
        )
        unrelated_staff_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=unrelated_staff_id,
            name="Other Canteen Staff",
            role="STAFF",
            tenant_id=self.tenant.id,
            canteen_id=uuid.uuid4(),
        )
        staff_prov_log_id = uuid.uuid4()
        PublicAdminProvisioningAuditLog.objects.create(
            id=staff_prov_log_id,
            tenant_id=self.tenant.id,
            actor_id=canteen_admin_id,
            target_user_id=staff_id,
            canteen_id=canteen_id,
            action="STAFF_PROVISIONED",
            target_role="STAFF",
            metadata={"staff_name": "Counter Staff"},
            created_at=datetime.now(dt_timezone.utc),
        )
        ca_token = _make_jwt(canteen_admin_id, "mgr@anna.edu")
        PublicOrder.objects.filter(id=order_id).update(status="COLLECTED")

        # Deleting an ordered menu item returns 409 MENU_ITEM_IN_USE instead of 500
        blocked_item_del = self.client.delete(
            f"/api/v1/canteens/{canteen_id}/items/{menu_item.id}",
            **self._auth(ca_token),
        )
        self.assertEqual(blocked_item_del.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(blocked_item_del.data["code"], "MENU_ITEM_IN_USE")

        with patch("infrastructure.supabase.client.SupabaseAdminClient.delete_user") as mock_del_user:
            ok_del = self.client.delete(
                f"/api/v1/canteens/{canteen_id}",
                **self._auth(self.uni_token),
            )
        self.assertEqual(ok_del.status_code, status.HTTP_204_NO_CONTENT)
        self.assertFalse(PublicCanteen.objects.filter(id=canteen_id).exists())
        self.assertFalse(PublicMenuItem.objects.filter(id=menu_item.id).exists())
        self.assertFalse(PublicProfile.objects.filter(id=canteen_admin_id).exists())
        self.assertFalse(PublicProfile.objects.filter(id=staff_id).exists())
        self.assertTrue(PublicProfile.objects.filter(id=unrelated_staff_id).exists())
        self.assertTrue(PublicProfile.objects.filter(id=self.student_id).exists())
        self.assertEqual(
            {call.args[0] for call in mock_del_user.call_args_list},
            {canteen_admin_id, staff_id},
        )
        preserved_log = PublicAdminProvisioningAuditLog.objects.get(id=staff_prov_log_id)
        self.assertIsNone(preserved_log.actor_id)
        self.assertIsNone(preserved_log.target_user_id)
        self.assertIsNone(preserved_log.canteen_id)

    def test_first_login_password_setup_and_provision_canteen_admin(self):
        # Set must_change_password=True on uni_admin
        PublicProfile.objects.filter(id=self.uni_admin_id).update(must_change_password=True)

        # Governance route blocked with 403 PASSWORD_SETUP_REQUIRED
        blocked = self.client.get("/api/v1/canteens/", **self._auth(self.uni_token))
        self.assertEqual(blocked.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(blocked.data["code"], "PASSWORD_SETUP_REQUIRED")

        # /accounts/me remains accessible
        me_resp = self.client.get("/api/v1/accounts/me", **self._auth(self.uni_token))
        self.assertEqual(me_resp.status_code, status.HTTP_200_OK)
        self.assertTrue(me_resp.data["must_change_password"])
        self.assertEqual(me_resp.data["tenant_slug"], "anna-univ")
        self.assertEqual(me_resp.data["tenant"]["slug"], "anna-univ")

        # Complete password setup
        with patch("infrastructure.supabase.client.SupabaseAdminClient.update_user_password") as mock_upd:
            setup_resp = self.client.post(
                "/api/v1/accounts/complete-password-setup",
                {"new_password": "NewStrongPassword123!"},
                format="json",
                **self._auth(self.uni_token),
            )
        self.assertEqual(setup_resp.status_code, status.HTTP_200_OK)
        self.assertFalse(setup_resp.data["must_change_password"])
        mock_upd.assert_called_once()
        self.assertTrue(
            PublicAdminProvisioningAuditLog.objects.filter(
                tenant_id=self.tenant.id,
                action="PASSWORD_ROTATED",
            ).exists()
        )

        # Provision canteen admin
        canteen = PublicCanteen.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            name="South Canteen",
            is_active=True,
        )
        new_uid = uuid.uuid4()
        with patch("infrastructure.supabase.client.SupabaseAdminClient.create_user", return_value=new_uid):
            prov_resp = self.client.post(
                "/api/v1/accounts/provision-canteen-admin",
                {
                    "name": "South Manager",
                    "email": "south@anna.edu",
                    "password": "TempPassword123!",
                    "canteen_id": str(canteen.id),
                },
                format="json",
                **self._auth(self.uni_token),
            )
        self.assertEqual(prov_resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(prov_resp.data["role"], "CANTEEN_ADMIN")
        self.assertTrue(prov_resp.data["must_change_password"])
        self.assertTrue(
            PublicAdminProvisioningAuditLog.objects.filter(
                tenant_id=self.tenant.id,
                target_user_id=new_uid,
                action="CANTEEN_ADMIN_PROVISIONED",
            ).exists()
        )

        # List canteen admins (all + filtered by canteen_id)
        list_ca_resp = self.client.get("/api/v1/accounts/canteen-admins", **self._auth(self.uni_token))
        self.assertEqual(list_ca_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(list_ca_resp.data["count"], 1)
        self.assertEqual(list_ca_resp.data["results"][0]["name"], "South Manager")
        self.assertEqual(str(list_ca_resp.data["results"][0]["canteen_id"]), str(canteen.id))

        filtered_ca_resp = self.client.get(
            f"/api/v1/accounts/canteen-admins?canteen_id={canteen.id}",
            **self._auth(self.uni_token),
        )
        self.assertEqual(filtered_ca_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(filtered_ca_resp.data["count"], 1)

    def test_strikes_list_reset_and_tenant_scoped_audit_apis(self):
        # Unsuspended student cannot access governance endpoints (403)
        unsuspended_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=unsuspended_id,
            name="Active Student",
            role="STUDENT",
            tenant_id=self.tenant.id,
        )
        active_student_token = _make_jwt(unsuspended_id, "active@anna.edu")
        student_resp = self.client.get("/api/v1/accounts/strikes", **self._auth(active_student_token))
        self.assertEqual(student_resp.status_code, status.HTTP_403_FORBIDDEN)

        # List strikes with search & suspended_only
        strikes_resp = self.client.get(
            "/api/v1/accounts/strikes?q=Aarav&suspended_only=true",
            **self._auth(self.uni_token),
        )
        self.assertEqual(strikes_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(strikes_resp.data["count"], 1)

        # Reset strikes
        reset_resp = self.client.post(
            f"/api/v1/accounts/{self.student_id}/reset-strikes",
            {"reason": "Medical excuse verified"},
            format="json",
            **self._auth(self.uni_token),
        )
        self.assertEqual(reset_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(reset_resp.data["strike_count"], 0)
        self.assertIsNone(reset_resp.data["suspended_until"])

        self.assertTrue(
            PublicStrikeAudit.objects.filter(
                tenant_id=self.tenant.id,
                student_id=self.student_id,
                action="STRIKES_RESET",
                strikes_before=3,
                strikes_after=0,
            ).exists()
        )

        # Audit endpoints strictly scoped to anna-univ
        PublicStrikeAudit.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.other_tenant.id,
            student_id=self.other_student_id,
            actor_id=uuid.uuid4(),
            action="STRIKES_RESET",
            strikes_before=2,
            strikes_after=0,
            created_at=datetime.now(dt_timezone.utc),
        )
        PublicOrderSecurityAuditLog.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=uuid.uuid4(),
            order_id=uuid.uuid4(),
            actor_id=self.uni_admin_id,
            action_type="VERIFICATION_SUCCESS",
            attempt_count=1,
            created_at=datetime.now(dt_timezone.utc),
        )
        PublicOrderSecurityAuditLog.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.other_tenant.id,
            canteen_id=uuid.uuid4(),
            order_id=uuid.uuid4(),
            actor_id=uuid.uuid4(),
            action_type="VERIFICATION_SUCCESS",
            attempt_count=1,
            created_at=datetime.now(dt_timezone.utc),
        )

        prov_audit = self.client.get("/api/v1/audit/provisioning", **self._auth(self.uni_token))
        self.assertEqual(prov_audit.status_code, status.HTTP_200_OK)
        self.assertEqual(prov_audit.data["count"], 1)

        strike_audit = self.client.get("/api/v1/audit/strikes", **self._auth(self.uni_token))
        self.assertEqual(strike_audit.status_code, status.HTTP_200_OK)
        self.assertEqual(strike_audit.data["count"], 1)

        sec_audit = self.client.get("/api/v1/audit/security", **self._auth(self.uni_token))
        self.assertEqual(sec_audit.status_code, status.HTTP_200_OK)
        self.assertEqual(sec_audit.data["count"], 1)

    def test_canteen_update_and_enriched_list_with_cross_tenant_guard(self):
        c1 = PublicCanteen.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            name="North Canteen",
            code="NC-01",
            is_active=True,
        )
        c2 = PublicCanteen.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            name="South Canteen",
            code="SC-01",
            is_active=True,
        )
        foreign_canteen = PublicCanteen.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.other_tenant.id,
            name="Foreign Canteen",
            code="FC-01",
            is_active=True,
        )
        cadmin_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=cadmin_id,
            name="North Canteen Admin",
            role="CANTEEN_ADMIN",
            tenant_id=self.tenant.id,
            canteen_id=c1.id,
            must_change_password=False,
        )

        # GET /api/v1/canteens/ returns assigned_canteen_admin and active_orders_count
        list_resp = self.client.get("/api/v1/canteens/", **self._auth(self.uni_token))
        self.assertEqual(list_resp.status_code, status.HTTP_200_OK)
        north_row = next(r for r in list_resp.data["results"] if str(r["id"]) == str(c1.id))
        self.assertEqual(north_row["assigned_canteen_admin"]["name"], "North Canteen Admin")
        self.assertEqual(north_row["active_orders_count"], 0)
        self.assertIn("created_at", north_row)

        # PATCH /api/v1/canteens/<canteen_id>/ updates name, code, is_active
        patch_resp = self.client.patch(
            f"/api/v1/canteens/{c1.id}/",
            {"name": "North Main Canteen", "code": "NMC-01", "is_active": False},
            format="json",
            **self._auth(self.uni_token),
        )
        self.assertEqual(patch_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(patch_resp.data["name"], "North Main Canteen")
        self.assertEqual(patch_resp.data["code"], "NMC-01")
        self.assertFalse(patch_resp.data["is_active"])
        self.assertEqual(patch_resp.data["assigned_canteen_admin"]["name"], "North Canteen Admin")

        # Duplicate name within same tenant -> 400
        dup_resp = self.client.patch(
            f"/api/v1/canteens/{c1.id}/",
            {"name": c2.name},
            format="json",
            **self._auth(self.uni_token),
        )
        self.assertEqual(dup_resp.status_code, status.HTTP_400_BAD_REQUEST)

        # Cross-tenant PATCH -> 403
        cross_resp = self.client.patch(
            f"/api/v1/canteens/{foreign_canteen.id}/",
            {"name": "Hijacked"},
            format="json",
            **self._auth(self.uni_token),
        )
        self.assertEqual(cross_resp.status_code, status.HTTP_403_FORBIDDEN)
