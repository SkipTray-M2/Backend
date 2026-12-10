"""Tests for PRD 5B Super Admin Control Plane (/api/v1/super-admin/* and IsSuperAdmin)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch
import uuid

from django.db import connection
from django.test import SimpleTestCase, override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from domain.accounts.policies import validate_password_strength
from infrastructure.auth.permissions import IsSuperAdmin
from infrastructure.persistence.models import (
    PublicAdminProvisioningAuditLog,
    PublicCanteen,
    PublicOrder,
    PublicOrderSecurityAuditLog,
    PublicProfile,
    PublicStrikeAudit,
    PublicTenant,
    PublicTenantSettings,
)
from interface.v1.tests import (
    TEST_JWT_SECRET,
    FakeSupabaseGateway,
    _build_ddl_statements,
    _make_supabase_jwt,
)


class IsSuperAdminPermissionUnitTests(SimpleTestCase):
    def setUp(self) -> None:
        self.permission = IsSuperAdmin()

    def test_allows_only_super_admin_with_completed_password_setup(self) -> None:
        super_ready = SimpleNamespace(
            is_authenticated=True,
            role="SUPER_ADMIN",
            must_change_password=False,
        )
        self.assertTrue(self.permission.has_permission(SimpleNamespace(user=super_ready), None))

        super_pending = SimpleNamespace(
            is_authenticated=True,
            role="SUPER_ADMIN",
            must_change_password=True,
        )
        self.assertFalse(self.permission.has_permission(SimpleNamespace(user=super_pending), None))

        anon = SimpleNamespace(is_authenticated=False, role="SUPER_ADMIN", must_change_password=False)
        self.assertFalse(self.permission.has_permission(SimpleNamespace(user=anon), None))

        for role in ("UNI_ADMIN", "CANTEEN_ADMIN", "STAFF", "STUDENT", "TEACHER", "GUEST"):
            other = SimpleNamespace(
                is_authenticated=True,
                role=role,
                must_change_password=False,
            )
            self.assertFalse(
                self.permission.has_permission(SimpleNamespace(user=other), None),
                msg=f"Role {role} must be denied by IsSuperAdmin",
            )


@override_settings(SUPABASE_JWT_SECRET=TEST_JWT_SECRET, SUPABASE_URL="", SECURE_SSL_REDIRECT=False)
class SuperAdminControlPlanePRD5BTests(APITestCase):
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

    def setUp(self) -> None:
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

        self.super_admin_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=self.super_admin_id,
            name="Root Super Admin",
            role="SUPER_ADMIN",
            must_change_password=False,
        )
        self.super_token = _make_supabase_jwt(self.super_admin_id, "super@skiptray.com")

        self.pending_super_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=self.pending_super_id,
            name="Pending Super Admin",
            role="SUPER_ADMIN",
            must_change_password=True,
        )
        self.pending_super_token = _make_supabase_jwt(
            self.pending_super_id, "pending-super@skiptray.com"
        )

    def tearDown(self) -> None:
        PublicStrikeAudit.objects.all().delete()
        PublicOrderSecurityAuditLog.objects.all().delete()
        PublicAdminProvisioningAuditLog.objects.all().delete()
        PublicOrder.objects.all().delete()
        PublicCanteen.objects.all().delete()
        PublicProfile.objects.all().delete()
        PublicTenantSettings.objects.all().delete()
        PublicTenant.objects.all().delete()

    def _auth(self, token: str) -> None:
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

    def test_accounts_me_patch_persists_and_returns_profile_phone(self) -> None:
        self._auth(self.super_token)
        patch_response = self.client.patch(
            "/api/v1/accounts/me/",
            {"phone": "+14155550123"},
            format="json",
        )
        self.assertEqual(patch_response.status_code, status.HTTP_200_OK)
        self.assertEqual(patch_response.json()["phone"], "+14155550123")

        get_response = self.client.get("/api/v1/accounts/me/")
        self.assertEqual(get_response.status_code, status.HTTP_200_OK)
        self.assertEqual(get_response.json()["phone"], "+14155550123")
        self.assertEqual(
            PublicProfile.objects.get(id=self.super_admin_id).phone,
            "+14155550123",
        )

    def test_super_admin_rbac_and_password_gate_across_roles(self) -> None:
        # Unauthenticated -> 401
        unauth = self.client.get("/api/v1/super-admin/tenants")
        self.assertEqual(unauth.status_code, status.HTTP_401_UNAUTHORIZED)

        # SUPER_ADMIN with must_change_password=True -> 403 on control-plane and audit endpoints
        self._auth(self.pending_super_token)
        for path in (
            "/api/v1/super-admin/overview",
            "/api/v1/super-admin/tenants",
            f"/api/v1/super-admin/tenants/{self.tenant.id}",
            f"/api/v1/super-admin/tenants/{self.tenant.id}/uni-admins",
            "/api/v1/tenants/",
            "/api/v1/platform/metrics",
            "/api/v1/audit/provisioning",
            "/api/v1/audit/security",
        ):
            resp = self.client.get(path)
            self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN, msg=f"Expected 403 for {path}")

        # /api/v1/accounts/me remains readable so portal can prompt password rotation
        me_resp = self.client.get("/api/v1/accounts/me")
        self.assertEqual(me_resp.status_code, status.HTTP_200_OK)
        self.assertTrue(me_resp.data["must_change_password"])

        # All non-SUPER_ADMIN roles receive 403 Forbidden
        for role in ("UNI_ADMIN", "CANTEEN_ADMIN", "STAFF", "STUDENT", "TEACHER", "GUEST"):
            uid = uuid.uuid4()
            PublicProfile.objects.create(
                id=uid,
                name=f"User {role}",
                role=role,
                tenant_id=self.tenant.id,
                must_change_password=False,
            )
            self._auth(_make_supabase_jwt(uid, f"{role.lower()}@annauniv.edu"))
            for path in ("/api/v1/super-admin/tenants", "/api/v1/super-admin/overview"):
                resp = self.client.get(path)
                self.assertEqual(
                    resp.status_code,
                    status.HTTP_403_FORBIDDEN,
                    msg=f"Expected 403 for role {role} on {path}",
                )
                self.assertEqual(resp.data["code"], "FORBIDDEN")

        # SUPER_ADMIN with must_change_password=False -> 200 OK
        self._auth(self.super_token)
        ok_resp = self.client.get("/api/v1/super-admin/tenants")
        self.assertEqual(ok_resp.status_code, status.HTTP_200_OK)

    def test_super_admin_tenant_create_list_update_and_suspend(self) -> None:
        self._auth(self.super_token)

        # Create with minimal payload (display_name defaults to name)
        created = self.client.post(
            "/api/v1/super-admin/tenants",
            {"name": "IIT Madras", "slug": "iit-madras"},
            format="json",
        )
        self.assertEqual(created.status_code, status.HTTP_201_CREATED)
        self.assertEqual(created.data["slug"], "iit-madras")
        self.assertTrue(created.data["is_active"])
        self.assertEqual(created.data["settings"]["display_name"], "IIT Madras")
        self.assertIsNotNone(created.data["created_at"])

        # Create accepting code alias
        created_code = self.client.post(
            "/api/v1/super-admin/tenants",
            {"name": "NIT Trichy", "code": "nit-trichy"},
            format="json",
        )
        self.assertEqual(created_code.status_code, status.HTTP_201_CREATED)
        self.assertEqual(created_code.data["slug"], "nit-trichy")

        # Duplicate slug / code -> 409 SLUG_EXISTS
        dup_slug = self.client.post(
            "/api/v1/super-admin/tenants",
            {"name": "Dup IITM", "slug": "iit-madras"},
            format="json",
        )
        self.assertEqual(dup_slug.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(dup_slug.data["code"], "SLUG_EXISTS")

        dup_code = self.client.post(
            "/api/v1/super-admin/tenants",
            {"name": "Dup NITT", "code": "nit-trichy"},
            format="json",
        )
        self.assertEqual(dup_code.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(dup_code.data["code"], "SLUG_EXISTS")

        # Conflicting slug + code -> 400
        conflict_payload = self.client.post(
            "/api/v1/super-admin/tenants",
            {"name": "Bad", "slug": "slug-one", "code": "slug-two"},
            format="json",
        )
        self.assertEqual(conflict_payload.status_code, status.HTTP_400_BAD_REQUEST)

        # List tenants with metadata & counts
        canteen = PublicCanteen.objects.create(
            id=uuid.uuid4(),
            tenant_id=created.data["id"],
            name="Himalaya Mess",
            is_active=True,
        )
        student_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=student_id,
            name="Student One",
            role="STUDENT",
            tenant_id=created.data["id"],
        )

        listed = self.client.get("/api/v1/super-admin/tenants?q=madras&is_active=true")
        self.assertEqual(listed.status_code, status.HTTP_200_OK)
        self.assertEqual(listed.data["count"], 1)
        item = listed.data["results"][0]
        self.assertEqual(item["name"], "IIT Madras")
        self.assertEqual(item["slug"], "iit-madras")
        self.assertEqual(item["canteens_count"], 1)
        self.assertEqual(item["profiles_count"], 1)

        # Empty PATCH -> 400 EMPTY_UPDATE
        empty_patch = self.client.patch(
            f"/api/v1/super-admin/tenants/{created.data['id']}",
            {},
            format="json",
        )
        self.assertEqual(empty_patch.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(empty_patch.data["code"], "EMPTY_UPDATE")

        # Duplicate slug via PATCH -> 409 SLUG_EXISTS
        dup_patch = self.client.patch(
            f"/api/v1/super-admin/tenants/{created.data['id']}",
            {"slug": "anna-univ"},
            format="json",
        )
        self.assertEqual(dup_patch.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(dup_patch.data["code"], "SLUG_EXISTS")

        # Partial PATCH updating name + partial settings without overwriting primary_color
        patched = self.client.patch(
            f"/api/v1/super-admin/tenants/{self.tenant.id}",
            {"name": "Anna University Chennai", "settings": {"display_name": "Anna Dining"}},
            format="json",
        )
        self.assertEqual(patched.status_code, status.HTTP_200_OK)
        self.assertEqual(patched.data["name"], "Anna University Chennai")
        self.assertEqual(patched.data["settings"]["display_name"], "Anna Dining")
        self.assertEqual(patched.data["settings"]["primary_color"], "#4F46E5")

        # Suspend tenant via PATCH -> revokes non-SUPER_ADMIN sessions and logs audit event
        gateway = FakeSupabaseGateway()
        with patch("interface.v1.views.build_use_cases") as mock_builder:
            from interface.v1.container import build_use_cases

            mock_builder.return_value = build_use_cases(auth_gateway=gateway)
            suspended = self.client.patch(
                f"/api/v1/super-admin/tenants/{created.data['id']}",
                {"is_active": False},
                format="json",
            )
        self.assertEqual(suspended.status_code, status.HTTP_200_OK)
        self.assertFalse(suspended.data["is_active"])
        self.assertIn(student_id, gateway.revoked_user_ids)
        self.assertNotIn(self.super_admin_id, gateway.revoked_user_ids)
        self.assertTrue(
            PublicAdminProvisioningAuditLog.objects.filter(
                tenant_id=created.data["id"],
                action="TENANT_STATUS_TOGGLED",
            ).exists()
        )
        self.assertTrue(PublicCanteen.objects.filter(id=canteen.id).exists())

        # Unknown tenant -> 404
        missing = self.client.patch(
            f"/api/v1/super-admin/tenants/{uuid.uuid4()}",
            {"is_active": False},
            format="json",
        )
        self.assertEqual(missing.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(missing.data["code"], "TENANT_NOT_FOUND")

    def test_super_admin_uni_admin_provisioning_and_rollback(self) -> None:
        self._auth(self.super_token)
        gateway = FakeSupabaseGateway(existing_emails={"existing@annauniv.edu"})

        with patch("interface.v1.views.build_use_cases") as mock_builder:
            from interface.v1.container import build_use_cases

            mock_builder.return_value = build_use_cases(auth_gateway=gateway)

            # Invalid tenant_id -> 404 TENANT_NOT_FOUND (auth gateway not called)
            missing_tenant_id = uuid.uuid4()
            not_found_post = self.client.post(
                f"/api/v1/super-admin/tenants/{missing_tenant_id}/uni-admins",
                {"name": "Dean", "email": "dean@missing.edu"},
                format="json",
            )
            self.assertEqual(not_found_post.status_code, status.HTTP_404_NOT_FOUND)
            self.assertEqual(not_found_post.data["code"], "TENANT_NOT_FOUND")
            self.assertEqual(len(gateway.created_users), 0)

            not_found_get = self.client.get(
                f"/api/v1/super-admin/tenants/{missing_tenant_id}/uni-admins"
            )
            self.assertEqual(not_found_get.status_code, status.HTTP_404_NOT_FOUND)

            # Duplicate email -> 409 EMAIL_EXISTS without orphaned profile
            dup_resp = self.client.post(
                f"/api/v1/super-admin/tenants/{self.tenant.id}/uni-admins",
                {"name": "Taken Admin", "email": "existing@annauniv.edu"},
                format="json",
            )
            self.assertEqual(dup_resp.status_code, status.HTTP_409_CONFLICT)
            self.assertEqual(dup_resp.data["code"], "EMAIL_EXISTS")
            self.assertFalse(PublicProfile.objects.filter(name="Taken Admin").exists())

            # Provision without password -> generates temporary_password and sets must_change_password=True
            auto_resp = self.client.post(
                f"/api/v1/super-admin/tenants/{self.tenant.id}/uni-admins",
                {"name": "Auto Admin", "email": "auto@annauniv.edu"},
                format="json",
            )
            self.assertEqual(auto_resp.status_code, status.HTTP_201_CREATED)
            self.assertEqual(auto_resp.data["role"], "UNI_ADMIN")
            self.assertEqual(str(auto_resp.data["tenant_id"]), str(self.tenant.id))
            self.assertIsNone(auto_resp.data["canteen_id"])
            self.assertTrue(auto_resp.data["must_change_password"])
            self.assertIn("temporary_password", auto_resp.data)
            validate_password_strength(auto_resp.data["temporary_password"])

            # Provision with explicit password -> does not echo temporary_password
            explicit_resp = self.client.post(
                f"/api/v1/super-admin/tenants/{self.tenant.id}/uni-admins",
                {
                    "name": "Explicit Admin",
                    "email": "explicit@annauniv.edu",
                    "password": "StrongTempPassword123!",
                },
                format="json",
            )
            self.assertEqual(explicit_resp.status_code, status.HTTP_201_CREATED)
            self.assertNotIn("temporary_password", explicit_resp.data)
            self.assertTrue(explicit_resp.data["must_change_password"])

            # Simulated UoW failure deletes created Supabase auth user and leaves zero orphaned profile
            with patch(
                "infrastructure.persistence.repositories.DjangoAccountRepository.create_uni_admin_profile",
                side_effect=RuntimeError("simulated db failure"),
            ):
                failed_resp = self.client.post(
                    f"/api/v1/super-admin/tenants/{self.tenant.id}/uni-admins",
                    {"name": "Orphan Check", "email": "orphan@annauniv.edu"},
                    format="json",
                )
            self.assertEqual(failed_resp.status_code, status.HTTP_500_INTERNAL_SERVER_ERROR)
            self.assertEqual(len(gateway.deleted_user_ids), 1)
            self.assertFalse(PublicProfile.objects.filter(name="Orphan Check").exists())

            # Inactive tenant -> 400 TENANT_INACTIVE
            PublicTenant.objects.filter(id=self.tenant.id).update(is_active=False)
            inactive_resp = self.client.post(
                f"/api/v1/super-admin/tenants/{self.tenant.id}/uni-admins",
                {"name": "Blocked Admin", "email": "blocked@annauniv.edu"},
                format="json",
            )
            self.assertEqual(inactive_resp.status_code, status.HTTP_400_BAD_REQUEST)
            self.assertEqual(inactive_resp.data["code"], "TENANT_INACTIVE")

        PublicTenant.objects.filter(id=self.tenant.id).update(is_active=True)

        # List UNI_ADMINs scoped to tenant
        listed = self.client.get(f"/api/v1/super-admin/tenants/{self.tenant.id}/uni-admins")
        self.assertEqual(listed.status_code, status.HTTP_200_OK)
        self.assertEqual(listed.data["count"], 2)
        self.assertEqual({row["name"] for row in listed.data["results"]}, {"Auto Admin", "Explicit Admin"})

    def test_super_admin_overview_aggregates_across_tenants(self) -> None:
        self._auth(self.super_token)
        suspended_tenant = PublicTenant.objects.create(
            id=uuid.uuid4(),
            name="SRM University",
            slug="srm-univ",
            is_active=False,
        )
        canteen_1 = PublicCanteen.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            name="North Canteen",
            is_active=True,
        )
        canteen_2 = PublicCanteen.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            name="South Canteen",
            is_active=False,
        )
        canteen_3 = PublicCanteen.objects.create(
            id=uuid.uuid4(),
            tenant_id=suspended_tenant.id,
            name="SRM Main",
            is_active=True,
        )
        uni_admin_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=uni_admin_id,
            name="SRM Uni Admin",
            role="UNI_ADMIN",
            tenant_id=suspended_tenant.id,
        )
        student_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=student_id,
            name="Student",
            role="STUDENT",
            tenant_id=self.tenant.id,
        )
        PublicOrder.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=canteen_1.id,
            user_id=student_id,
            status="PLACED",
            created_at="2026-12-03T08:00:00Z",
        )
        PublicOrder.objects.create(
            id=uuid.uuid4(),
            tenant_id=suspended_tenant.id,
            canteen_id=canteen_3.id,
            user_id=student_id,
            status="COLLECTED",
            created_at="2026-12-03T08:05:00Z",
        )
        self.assertTrue(PublicCanteen.objects.filter(id=canteen_2.id).exists())

        overview = self.client.get("/api/v1/super-admin/overview")
        self.assertEqual(overview.status_code, status.HTTP_200_OK)
        self.assertEqual(overview.data["total_tenants"], 2)
        self.assertEqual(overview.data["active_tenants"], 1)
        self.assertEqual(overview.data["suspended_tenants"], 1)
        self.assertEqual(overview.data["total_canteens"], 3)
        self.assertEqual(overview.data["active_canteens"], 2)
        self.assertEqual(overview.data["total_users"], 4)  # 2 super admins + uni_admin + student
        self.assertEqual(overview.data["total_orders"], 2)
        self.assertEqual(overview.data["total_uni_admins"], 1)

    def test_platform_audit_routes_and_suspended_tenant_403(self) -> None:
        other_tenant = PublicTenant.objects.create(
            id=uuid.uuid4(),
            name="Beta University",
            slug="beta-univ",
            is_active=True,
        )
        uni_admin_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=uni_admin_id,
            name="Anna Uni Admin",
            role="UNI_ADMIN",
            tenant_id=self.tenant.id,
            must_change_password=False,
        )
        student_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=student_id,
            name="Anna Student",
            role="STUDENT",
            tenant_id=self.tenant.id,
            must_change_password=False,
        )
        canteen = PublicCanteen.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            name="North Canteen",
            is_active=True,
        )

        PublicAdminProvisioningAuditLog.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            actor_id=self.super_admin_id,
            action="UNI_ADMIN_PROVISIONED",
        )
        PublicAdminProvisioningAuditLog.objects.create(
            id=uuid.uuid4(),
            tenant_id=other_tenant.id,
            actor_id=self.super_admin_id,
            action="UNI_ADMIN_PROVISIONED",
        )
        PublicStrikeAudit.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            actor_id=uni_admin_id,
            student_id=student_id,
            action="STRIKES_RESET",
            strikes_before=3,
            strikes_after=0,
        )
        PublicStrikeAudit.objects.create(
            id=uuid.uuid4(),
            tenant_id=other_tenant.id,
            actor_id=self.super_admin_id,
            student_id=uuid.uuid4(),
            action="STRIKES_RESET",
            strikes_before=1,
            strikes_after=0,
        )
        PublicOrderSecurityAuditLog.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=canteen.id,
            order_id=uuid.uuid4(),
            actor_id=student_id,
            action_type="OTP_GENERATED",
        )
        PublicOrderSecurityAuditLog.objects.create(
            id=uuid.uuid4(),
            tenant_id=other_tenant.id,
            canteen_id=uuid.uuid4(),
            order_id=uuid.uuid4(),
            actor_id=uuid.uuid4(),
            action_type="OTP_LOCKED",
        )

        uni_token = _make_supabase_jwt(uni_admin_id, "uni@annauniv.edu")
        student_token = _make_supabase_jwt(student_id, "stu@annauniv.edu")

        # UNI_ADMIN gets 403 Forbidden on /api/v1/platform/audit/*
        self._auth(uni_token)
        for path in (
            "/api/v1/platform/audit/provisioning",
            "/api/v1/platform/audit/strikes",
            "/api/v1/platform/audit/security",
        ):
            r_forbidden = self.client.get(path, HTTP_X_TENANT_SLUG="anna-univ")
            self.assertEqual(r_forbidden.status_code, status.HTTP_403_FORBIDDEN)

        # UNI_ADMIN cannot query cross-tenant via ?tenant_id= on /api/v1/audit/*
        for path in (
            f"/api/v1/audit/provisioning?tenant_id={other_tenant.id}",
            f"/api/v1/audit/strikes?tenant_id={other_tenant.id}",
            f"/api/v1/audit/security?tenant_id={other_tenant.id}",
        ):
            r_cross = self.client.get(path, HTTP_X_TENANT_SLUG="anna-univ")
            self.assertEqual(r_cross.status_code, status.HTTP_403_FORBIDDEN)

        # UNI_ADMIN gets 200 OK scoped strictly to own tenant on /api/v1/audit/*
        for path in (
            "/api/v1/audit/provisioning",
            "/api/v1/audit/strikes",
            "/api/v1/audit/security",
        ):
            r_own = self.client.get(path, HTTP_X_TENANT_SLUG="anna-univ")
            self.assertEqual(r_own.status_code, status.HTTP_200_OK)
            self.assertEqual(r_own.data["count"], 1)

        # SUPER_ADMIN gets 200 OK with cross-tenant results on /api/v1/platform/audit/*
        self._auth(self.super_token)
        for path in (
            "/api/v1/platform/audit/provisioning",
            "/api/v1/platform/audit/strikes",
            "/api/v1/platform/audit/security",
        ):
            r_super = self.client.get(path)
            self.assertEqual(r_super.status_code, status.HTTP_200_OK)
            self.assertEqual(r_super.data["count"], 2)

        # Suspended tenant returns 403 TENANT_SUSPENDED consistently for non-SUPER_ADMIN users
        PublicTenant.objects.filter(id=self.tenant.id).update(is_active=False)
        self._auth(uni_token)
        r_uni_susp = self.client.get("/api/v1/canteens/", HTTP_X_TENANT_SLUG="anna-univ")
        self.assertEqual(r_uni_susp.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(r_uni_susp.data["code"], "TENANT_SUSPENDED")

        self._auth(student_token)
        r_stu_susp = self.client.get("/api/v1/orders/active", HTTP_X_TENANT_SLUG="anna-univ")
        self.assertEqual(r_stu_susp.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(r_stu_susp.data["code"], "TENANT_SUSPENDED")

        # SUPER_ADMIN remains unaffected when inspecting platform control plane
        self._auth(self.super_token)
        r_super_ok = self.client.get("/api/v1/super-admin/tenants")
        self.assertEqual(r_super_ok.status_code, status.HTTP_200_OK)
