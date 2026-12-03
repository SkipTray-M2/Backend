from unittest.mock import patch
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.models import AdminProvisioningAuditLog, StrikeAudit, User, UserRole
from canteens.models import Canteen, CanteenTaxConfig, LunchSlotConfig
from tenants.models import Tenant, TenantSettings


def auth_client(user: User, tenant_slug: str | None = None) -> APIClient:
    client = APIClient()
    refresh = RefreshToken.for_user(user)
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {str(refresh.access_token)}")
    if tenant_slug:
        client.defaults["HTTP_X_TENANT_SLUG"] = tenant_slug
    return client


class PRD4BUniversityGovernanceTests(TestCase):
    def setUp(self):
        self.default_tenant = Tenant.objects.create(name="Default Uni", slug="default", is_active=True)
        self.tenant = Tenant.objects.create(name="Demo Uni", slug="demo-uni", is_active=True)
        TenantSettings.objects.create(tenant=self.tenant, display_name="Demo Uni")
        self.other_tenant = Tenant.objects.create(name="Other Uni", slug="other-uni", is_active=True)
        self.suspended_tenant = Tenant.objects.create(name="Suspended Uni", slug="suspended-uni", is_active=False)

        self.uni_admin = User.objects.create_user(
            email="uni@demo-uni.edu",
            password="StrongPassword123!",
            full_name="Uni Admin",
            role=UserRole.UNI_ADMIN,
            tenant=self.tenant,
        )
        self.student = User.objects.create_user(
            email="student@demo-uni.edu",
            password="StrongPassword123!",
            full_name="Student One",
            role=UserRole.STUDENT,
            tenant=self.tenant,
            strike_count=3,
            suspended_until=timezone.now() + timedelta(days=2),
        )

    def test_resolve_tenant_4_tier_precedence_and_suspended_tenant(self):
        client = auth_client(self.uni_admin)
        # 4. Fallback to default -> uni_admin belongs to demo-uni -> 403 cross-tenant
        r_default = client.get("/api/v1/accounts/me")
        self.assertEqual(r_default.status_code, 403)

        # 3. Host subdomain
        r_host = client.get("/api/v1/accounts/me", HTTP_HOST="demo-uni.skiptray.com")
        self.assertEqual(r_host.status_code, 200)
        self.assertEqual(r_host.data["tenant_settings"]["display_name"], "Demo Uni")

        # 2. Query param overrides host
        r_query = client.get("/api/v1/accounts/me?tenant=other-uni", HTTP_HOST="demo-uni.skiptray.com")
        self.assertEqual(r_query.status_code, 403)

        # 1. X-Tenant-Slug overrides query param
        r_header = client.get(
            "/api/v1/accounts/me?tenant=other-uni",
            HTTP_X_TENANT_SLUG="demo-uni",
        )
        self.assertEqual(r_header.status_code, 200)

        # Suspended tenant -> 403
        suspended_user = User.objects.create_user(
            email="u@suspended.edu",
            password="StrongPassword123!",
            full_name="Susp",
            role=UserRole.UNI_ADMIN,
            tenant=self.suspended_tenant,
        )
        r_susp = auth_client(suspended_user, "suspended-uni").get("/api/v1/accounts/me")
        self.assertEqual(r_susp.status_code, 403)
        self.assertEqual(r_susp.data["code"], "TENANT_SUSPENDED")

    def test_must_change_password_guard_and_first_login_setup(self):
        canteen = Canteen.objects.create(tenant=self.tenant, name="Main Canteen")
        client_admin = auth_client(self.uni_admin, "demo-uni")
        r_prov = client_admin.post(
            "/api/v1/accounts/provision-canteen-admin",
            {
                "name": "Canteen Boss",
                "email": "boss@demo-uni.edu",
                "password": "TempPassword123!",
                "canteen_id": str(canteen.id),
            },
            format="json",
        )
        self.assertEqual(r_prov.status_code, 201)
        boss = User.objects.get(email="boss@demo-uni.edu")
        self.assertTrue(boss.must_change_password)

        boss_client = auth_client(boss, "demo-uni")
        # Restricted route blocked with 403
        self.assertEqual(boss_client.get("/api/v1/canteens/").status_code, 403)
        # /accounts/me allowed
        self.assertEqual(boss_client.get("/api/v1/accounts/me").status_code, 200)

        # Complete password setup with mocked Supabase rotation
        with patch("tenants.governance.rotate_supabase_password") as mock_rot:
            r_setup = boss_client.post(
                "/api/v1/accounts/complete-password-setup",
                {"new_password": "NewStrongPassword999!"},
                format="json",
            )
            self.assertEqual(r_setup.status_code, 200)
            mock_rot.assert_called_once()

        boss.refresh_from_db()
        self.assertFalse(boss.must_change_password)
        self.assertTrue(boss.check_password("NewStrongPassword999!"))
        self.assertFalse(boss.check_password("TempPassword123!"))
        self.assertTrue(
            AdminProvisioningAuditLog.objects.filter(
                target_user=boss, action="PASSWORD_ROTATED"
            ).exists()
        )
        # Restricted route now allowed
        self.assertEqual(boss_client.get("/api/v1/canteens/").status_code, 200)

    def test_tenant_settings_validation_and_canteen_lifecycle(self):
        client = auth_client(self.uni_admin, "demo-uni")
        r_bad_color = client.put(
            "/api/v1/tenants/current/settings",
            {
                "display_name": "Demo Uni",
                "logo_url": "",
                "primary_color": "not-hex",
                "timezone": "Asia/Kolkata",
            },
            format="json",
        )
        self.assertEqual(r_bad_color.status_code, 400)
        self.assertEqual(r_bad_color.data["code"], "INVALID_COLOR_FORMAT")

        r_ok = client.put(
            "/api/v1/tenants/current/settings",
            {
                "display_name": "Demo University Updated",
                "logo_url": "https://example.com/logo.png",
                "primary_color": "#112233",
                "timezone": "Asia/Kolkata",
            },
            format="json",
        )
        self.assertEqual(r_ok.status_code, 200)

        # Create canteen -> creates default LunchSlotConfig + CanteenTaxConfig
        r_create = client.post(
            "/api/v1/canteens/",
            {"name": "North Block Cafe", "code": "NBC"},
            format="json",
        )
        self.assertEqual(r_create.status_code, 201)
        canteen_id = r_create.data["id"]
        self.assertEqual(LunchSlotConfig.objects.filter(canteen_id=canteen_id).count(), 3)
        self.assertTrue(CanteenTaxConfig.objects.filter(canteen_id=canteen_id).exists())

        # Safe deletion blocked when active orders exist
        with patch("tenants.governance._count_active_orders_for_canteen", return_value=2):
            r_del_block = client.delete(f"/api/v1/canteens/{canteen_id}")
            self.assertEqual(r_del_block.status_code, 409)
            self.assertEqual(r_del_block.data["code"], "ACTIVE_ORDERS_EXIST")

        # Safe deletion succeeds when 0 active orders
        with patch("tenants.governance._count_active_orders_for_canteen", return_value=0):
            r_del_ok = client.delete(f"/api/v1/canteens/{canteen_id}")
            self.assertEqual(r_del_ok.status_code, 204)

    def test_strike_reset_and_tenant_scoped_audits(self):
        client = auth_client(self.uni_admin, "demo-uni")
        r_list = client.get("/api/v1/accounts/strikes?suspended_only=true")
        self.assertEqual(r_list.status_code, 200)
        self.assertEqual(len(r_list.data), 1)

        r_reset = client.post(
            f"/api/v1/accounts/{self.student.id}/reset-strikes",
            {"reason": "Medical excuse verified"},
            format="json",
        )
        self.assertEqual(r_reset.status_code, 200)
        self.student.refresh_from_db()
        self.assertEqual(self.student.strike_count, 0)
        self.assertIsNone(self.student.suspended_until)
        self.assertTrue(StrikeAudit.objects.filter(student=self.student, tenant=self.tenant).exists())

        self.assertEqual(client.get("/api/v1/audit/provisioning").status_code, 200)
        self.assertEqual(client.get("/api/v1/audit/strikes").status_code, 200)
        self.assertEqual(client.get("/api/v1/audit/security").status_code, 200)
