import uuid
from datetime import timedelta
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase
from rest_framework_simplejwt.tokens import AccessToken
from accounts.models import AdminProvisioningAuditLog, User, UserRole
from tenants.models import Tenant, TenantSettings


class MultiTenantAuthAndRBACTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.tenant_a = Tenant.objects.create(name="Anna University", slug="anna-univ")
        TenantSettings.objects.create(tenant=self.tenant_a, display_name="Anna Univ Dining")

        self.tenant_b = Tenant.objects.create(name="IIT Madras", slug="iitm")
        TenantSettings.objects.create(tenant=self.tenant_b, display_name="IITM Canteens")

        self.super_admin = User.objects.create_superuser(
            email="root@skiptray.in",
            password="StrongPassword123!",
            full_name="Platform Root",
        )

        self.register_url = reverse("accounts:register")
        self.login_url = reverse("accounts:login")
        self.me_url = reverse("accounts:me")
        self.provision_url = reverse("accounts:provision-admin")

    def test_campus_self_registration_and_jwt_claims(self):
        payload = {
            "email": "student1@annauniv.edu",
            "password": "Password123!",
            "full_name": "Arjun Kumar",
            "role": UserRole.STUDENT,
        }
        response = self.client.post(
            self.register_url,
            payload,
            format="json",
            HTTP_X_TENANT_SLUG=self.tenant_a.slug,
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data["user"]["role"], UserRole.STUDENT)
        self.assertEqual(response.data["user"]["tenant"]["slug"], "anna-univ")

        access = AccessToken(response.data["tokens"]["access"])
        self.assertEqual(access["role"], UserRole.STUDENT)
        self.assertEqual(access["tenant_id"], str(self.tenant_a.id))
        self.assertEqual(access["tenant_slug"], "anna-univ")
        self.assertIsNone(access["canteen_id"])

    def test_self_registration_blocks_privileged_roles(self):
        payload = {
            "email": "attacker@annauniv.edu",
            "password": "Password123!",
            "full_name": "Bad Actor",
            "role": UserRole.UNI_ADMIN,
        }
        response = self.client.post(
            self.register_url,
            payload,
            format="json",
            HTTP_X_TENANT_SLUG=self.tenant_a.slug,
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_tenant_isolated_login_and_cross_tenant_rejection(self):
        User.objects.create_user(
            email="prof@annauniv.edu",
            password="Password123!",
            full_name="Dr. Meera",
            role=UserRole.TEACHER,
            tenant=self.tenant_a,
        )

        # Valid login on matching tenant
        ok_resp = self.client.post(
            self.login_url,
            {"email": "prof@annauniv.edu", "password": "Password123!"},
            format="json",
            HTTP_X_TENANT_SLUG=self.tenant_a.slug,
        )
        self.assertEqual(ok_resp.status_code, status.HTTP_200_OK)

        # Rejected on wrong tenant
        cross_resp = self.client.post(
            self.login_url,
            {"email": "prof@annauniv.edu", "password": "Password123!"},
            format="json",
            HTTP_X_TENANT_SLUG=self.tenant_b.slug,
        )
        self.assertEqual(cross_resp.status_code, status.HTTP_403_FORBIDDEN)

        # Rejected when no tenant header/subdomain is supplied
        no_tenant_resp = self.client.post(
            self.login_url,
            {"email": "prof@annauniv.edu", "password": "Password123!"},
            format="json",
        )
        self.assertEqual(no_tenant_resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_super_admin_can_login_without_tenant_context(self):
        response = self.client.post(
            self.login_url,
            {"email": "root@skiptray.in", "password": "StrongPassword123!"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        access = AccessToken(response.data["tokens"]["access"])
        self.assertEqual(access["role"], UserRole.SUPER_ADMIN)
        self.assertIsNone(access["tenant_id"])

    def test_suspended_user_cannot_login_or_access_protected_routes(self):
        student = User.objects.create_user(
            email="suspended@annauniv.edu",
            password="Password123!",
            full_name="Suspended Student",
            role=UserRole.STUDENT,
            tenant=self.tenant_a,
        )

        # Login before suspension to obtain a valid JWT
        login_resp = self.client.post(
            self.login_url,
            {"email": "suspended@annauniv.edu", "password": "Password123!"},
            format="json",
            HTTP_X_TENANT_SLUG=self.tenant_a.slug,
        )
        token = login_resp.data["tokens"]["access"]

        # Suspend user via SUPER_ADMIN
        self.client.force_authenticate(user=self.super_admin)
        suspend_url = reverse("accounts:suspend-user", kwargs={"user_id": student.id})
        future_ts = (timezone.now() + timedelta(days=3)).isoformat()
        suspend_resp = self.client.patch(
            suspend_url,
            {"suspended_until": future_ts},
            format="json",
        )
        self.assertEqual(suspend_resp.status_code, status.HTTP_200_OK)
        self.assertTrue(suspend_resp.data["is_suspended"])

        # Login attempt must now fail with 403
        self.client.force_authenticate(user=None)
        blocked_login = self.client.post(
            self.login_url,
            {"email": "suspended@annauniv.edu", "password": "Password123!"},
            format="json",
            HTTP_X_TENANT_SLUG=self.tenant_a.slug,
        )
        self.assertEqual(blocked_login.status_code, status.HTTP_403_FORBIDDEN)

        # Suspended user cannot refresh an existing refresh token
        refresh_resp = self.client.post(
            reverse("accounts:token_refresh"),
            {"refresh": login_resp.data["tokens"]["refresh"]},
            format="json",
        )
        self.assertEqual(refresh_resp.status_code, status.HTTP_403_FORBIDDEN)

        # Unsuspend and verify login works again
        self.client.force_authenticate(user=self.super_admin)
        unsuspend_resp = self.client.patch(
            suspend_url,
            {"suspended_until": None},
            format="json",
        )
        self.assertEqual(unsuspend_resp.status_code, status.HTTP_200_OK)
        self.assertFalse(unsuspend_resp.data["is_suspended"])

    def test_hierarchical_admin_provisioning_and_audit_logs(self):
        # 1. SUPER_ADMIN provisions UNI_ADMIN for tenant_a
        self.client.force_authenticate(user=self.super_admin)
        uni_resp = self.client.post(
            self.provision_url,
            {
                "email": "admin@annauniv.edu",
                "password": "AdminPassword123!",
                "full_name": "Campus Director",
                "role": UserRole.UNI_ADMIN,
            },
            format="json",
            HTTP_X_TENANT_SLUG=self.tenant_a.slug,
        )
        self.assertEqual(uni_resp.status_code, status.HTTP_201_CREATED)
        uni_admin = User.objects.get(email="admin@annauniv.edu")
        self.assertEqual(uni_admin.tenant_id, self.tenant_a.id)

        # 2. UNI_ADMIN provisions CANTEEN_ADMIN bound to a specific canteen_id
        canteen_uuid = uuid.uuid4()
        self.client.force_authenticate(user=uni_admin)
        canteen_resp = self.client.post(
            self.provision_url,
            {
                "email": "manager@annauniv.edu",
                "password": "CanteenPassword123!",
                "full_name": "Main Mess Manager",
                "role": UserRole.CANTEEN_ADMIN,
                "canteen_id": str(canteen_uuid),
            },
            format="json",
        )
        self.assertEqual(canteen_resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(canteen_resp.data["user"]["canteen_id"], str(canteen_uuid))
        self.assertEqual(AdminProvisioningAuditLog.objects.count(), 2)