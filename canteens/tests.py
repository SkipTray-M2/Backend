from datetime import time, timedelta
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase
from accounts.models import AdminProvisioningAuditLog, User, UserRole
from canteens.models import Canteen
from tenants.models import Tenant, TenantSettings


class CanteenModuleAPITests(APITestCase):
    def setUp(self):
        self.tenant_a = Tenant.objects.create(name="Anna University", slug="anna-univ")
        TenantSettings.objects.create(
            tenant=self.tenant_a,
            display_name="Anna Univ Dining",
        )

        self.tenant_b = Tenant.objects.create(name="IIT Madras", slug="iitm")
        TenantSettings.objects.create(
            tenant=self.tenant_b,
            display_name="IITM Dining",
        )

        self.super_admin = User.objects.create_superuser(
            email="super@skiptray.in",
            password="Password123!",
            full_name="Platform Super Admin",
        )
        self.uni_admin_a = User.objects.create_user(
            email="uniadmin@annauniv.edu",
            password="Password123!",
            full_name="Anna Uni Admin",
            role=UserRole.UNI_ADMIN,
            tenant=self.tenant_a,
        )
        self.uni_admin_b = User.objects.create_user(
            email="uniadmin@iitm.ac.in",
            password="Password123!",
            full_name="IITM Uni Admin",
            role=UserRole.UNI_ADMIN,
            tenant=self.tenant_b,
        )
        self.student_a = User.objects.create_user(
            email="student@annauniv.edu",
            password="Password123!",
            full_name="Student A",
            role=UserRole.STUDENT,
            tenant=self.tenant_a,
        )

        self.canteen_a1 = Canteen.objects.create(
            tenant=self.tenant_a,
            name="Central Mess",
            location_block="Block A",
            opening_time=time(8, 0),
            closing_time=time(20, 0),
            prep_buffer_minutes=10,
        )
        self.canteen_a2 = Canteen.objects.create(
            tenant=self.tenant_a,
            name="Night Canteen",
            location_block="Hostel Zone",
            opening_time=time(18, 0),
            closing_time=time(23, 30),
            prep_buffer_minutes=15,
        )
        self.inactive_canteen_a = Canteen.objects.create(
            tenant=self.tenant_a,
            name="Archived Kiosk",
            location_block="Old Wing",
            opening_time=time(9, 0),
            closing_time=time(17, 0),
            is_active=False,
        )
        self.canteen_b1 = Canteen.objects.create(
            tenant=self.tenant_b,
            name="Himalaya Mess",
            location_block="North Campus",
            opening_time=time(7, 30),
            closing_time=time(21, 0),
        )

        self.canteen_admin_a1 = User.objects.create_user(
            email="canteenadmin1@annauniv.edu",
            password="Password123!",
            full_name="Canteen Admin 1",
            role=UserRole.CANTEEN_ADMIN,
            tenant=self.tenant_a,
            canteen_id=self.canteen_a1.id,
        )
        self.unassigned_canteen_admin_a = User.objects.create_user(
            email="canteenadmin_new@annauniv.edu",
            password="Password123!",
            full_name="New Canteen Admin",
            role=UserRole.CANTEEN_ADMIN,
            tenant=self.tenant_a,
        )

        self.tenant_create_url = reverse("canteens:tenant-create")
        self.tenant_branding_url = reverse("canteens:tenant-branding")
        self.canteen_list_create_url = reverse("canteens:canteen-list-create")

    def test_super_admin_onboards_university_tenant_atomically(self):
        self.client.force_authenticate(user=self.super_admin)
        response = self.client.post(
            self.tenant_create_url,
            {
                "name": "NIT Trichy",
                "slug": "  NIT-Trichy ",
                "display_name": "NITT Campus Dining",
                "logo_url": "https://cdn.skiptray.in/nitt.png",
                "primary_color": "#0F4C81",
                "timezone": "Asia/Kolkata",
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data["slug"], "nit-trichy")
        self.assertEqual(response.data["settings"]["display_name"], "NITT Campus Dining")
        self.assertTrue(Tenant.objects.filter(slug="nit-trichy").exists())
        self.assertTrue(TenantSettings.objects.filter(tenant__slug="nit-trichy").exists())

        reserved_resp = self.client.post(
            self.tenant_create_url,
            {"name": "System", "slug": "SYSTEM", "display_name": "System"},
            format="json",
        )
        self.assertEqual(reserved_resp.status_code, status.HTTP_400_BAD_REQUEST)

        dup_resp = self.client.post(
            self.tenant_create_url,
            {"name": "Anna Duplicate", "slug": "anna-univ", "display_name": "Dup"},
            format="json",
        )
        self.assertEqual(dup_resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_non_super_admin_cannot_create_tenant(self):
        self.client.force_authenticate(user=self.uni_admin_a)
        response = self.client.post(
            self.tenant_create_url,
            {"name": "VIT", "slug": "vit", "display_name": "VIT Dining"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_tenant_branding_update_rbac_and_cross_tenant_isolation(self):
        self.client.force_authenticate(user=self.uni_admin_a)
        ok_resp = self.client.patch(
            self.tenant_branding_url,
            {"display_name": "Anna Food Court", "primary_color": "#2A4B7C"},
            format="json",
            HTTP_X_TENANT_SLUG=self.tenant_a.slug,
        )
        self.assertEqual(ok_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(ok_resp.data["display_name"], "Anna Food Court")
        self.assertEqual(ok_resp.data["primary_color"], "#2A4B7C")

        cross_resp = self.client.patch(
            self.tenant_branding_url,
            {"display_name": "Hacked IITM"},
            format="json",
            HTTP_X_TENANT_SLUG=self.tenant_b.slug,
        )
        self.assertEqual(cross_resp.status_code, status.HTTP_403_FORBIDDEN)

        self.client.force_authenticate(user=self.super_admin)
        super_resp = self.client.patch(
            self.tenant_branding_url,
            {"primary_color": "invalid-hex"},
            format="json",
            HTTP_X_TENANT_SLUG=self.tenant_b.slug,
        )
        self.assertEqual(super_resp.status_code, status.HTTP_400_BAD_REQUEST)

        self.client.force_authenticate(user=self.canteen_admin_a1)
        forbidden_resp = self.client.patch(
            self.tenant_branding_url,
            {"display_name": "Nope"},
            format="json",
            HTTP_X_TENANT_SLUG=self.tenant_a.slug,
        )
        self.assertEqual(forbidden_resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_create_canteen_validation_and_permissions(self):
        self.client.force_authenticate(user=self.uni_admin_a)

        ok_resp = self.client.post(
            self.canteen_list_create_url,
            {
                "name": "Engineering Block Cafe",
                "location_block": "ECE Building",
                "opening_time": "08:00:00",
                "closing_time": "19:00:00",
                "prep_buffer_minutes": 12,
            },
            format="json",
            HTTP_X_TENANT_SLUG=self.tenant_a.slug,
        )
        self.assertEqual(ok_resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(ok_resp.data["name"], "Engineering Block Cafe")

        bad_hours_resp = self.client.post(
            self.canteen_list_create_url,
            {
                "name": "Broken Hours Cafe",
                "opening_time": "18:00:00",
                "closing_time": "09:00:00",
            },
            format="json",
            HTTP_X_TENANT_SLUG=self.tenant_a.slug,
        )
        self.assertEqual(bad_hours_resp.status_code, status.HTTP_400_BAD_REQUEST)

        dup_name_resp = self.client.post(
            self.canteen_list_create_url,
            {
                "name": "Central Mess",
                "opening_time": "08:00:00",
                "closing_time": "18:00:00",
            },
            format="json",
            HTTP_X_TENANT_SLUG=self.tenant_a.slug,
        )
        self.assertEqual(dup_name_resp.status_code, status.HTTP_400_BAD_REQUEST)

        missing_tenant_resp = self.client.post(
            self.canteen_list_create_url,
            {
                "name": "No Tenant Cafe",
                "opening_time": "08:00:00",
                "closing_time": "18:00:00",
            },
            format="json",
        )
        self.assertEqual(missing_tenant_resp.status_code, status.HTTP_400_BAD_REQUEST)

        cross_tenant_resp = self.client.post(
            self.canteen_list_create_url,
            {
                "name": "Cross Tenant Cafe",
                "opening_time": "08:00:00",
                "closing_time": "18:00:00",
            },
            format="json",
            HTTP_X_TENANT_SLUG=self.tenant_b.slug,
        )
        self.assertEqual(cross_tenant_resp.status_code, status.HTTP_403_FORBIDDEN)

        self.client.force_authenticate(user=self.student_a)
        student_resp = self.client.post(
            self.canteen_list_create_url,
            {
                "name": "Student Cafe",
                "opening_time": "08:00:00",
                "closing_time": "18:00:00",
            },
            format="json",
            HTTP_X_TENANT_SLUG=self.tenant_a.slug,
        )
        self.assertEqual(student_resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_list_and_detail_active_canteens_strictly_tenant_isolated(self):
        unauth_resp = self.client.get(
            self.canteen_list_create_url,
            HTTP_X_TENANT_SLUG=self.tenant_a.slug,
        )
        self.assertEqual(unauth_resp.status_code, status.HTTP_401_UNAUTHORIZED)

        self.client.force_authenticate(user=self.student_a)
        list_resp = self.client.get(
            self.canteen_list_create_url,
            HTTP_X_TENANT_SLUG=self.tenant_a.slug,
        )
        self.assertEqual(list_resp.status_code, status.HTTP_200_OK)
        returned_ids = {item["id"] for item in list_resp.data}
        self.assertEqual(returned_ids, {str(self.canteen_a1.id), str(self.canteen_a2.id)})

        detail_ok = self.client.get(
            reverse("canteens:canteen-detail-update", args=[self.canteen_a1.id]),
            HTTP_X_TENANT_SLUG=self.tenant_a.slug,
        )
        self.assertEqual(detail_ok.status_code, status.HTTP_200_OK)

        detail_cross_tenant = self.client.get(
            reverse("canteens:canteen-detail-update", args=[self.canteen_b1.id]),
            HTTP_X_TENANT_SLUG=self.tenant_a.slug,
        )
        self.assertEqual(detail_cross_tenant.status_code, status.HTTP_404_NOT_FOUND)

        detail_inactive = self.client.get(
            reverse("canteens:canteen-detail-update", args=[self.inactive_canteen_a.id]),
            HTTP_X_TENANT_SLUG=self.tenant_a.slug,
        )
        self.assertEqual(detail_inactive.status_code, status.HTTP_404_NOT_FOUND)

    def test_update_canteen_and_toggle_status_rbac_and_hours_validation(self):
        self.client.force_authenticate(user=self.canteen_admin_a1)

        update_own_resp = self.client.patch(
            reverse("canteens:canteen-detail-update", args=[self.canteen_a1.id]),
            {"prep_buffer_minutes": 20, "location_block": "New Block A"},
            format="json",
        )
        self.assertEqual(update_own_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(update_own_resp.data["prep_buffer_minutes"], 20)

        invalid_hours_resp = self.client.patch(
            reverse("canteens:canteen-detail-update", args=[self.canteen_a1.id]),
            {"opening_time": "21:00:00"},
            format="json",
        )
        self.assertEqual(invalid_hours_resp.status_code, status.HTTP_400_BAD_REQUEST)

        toggle_own_resp = self.client.patch(
            reverse("canteens:canteen-status", args=[self.canteen_a1.id]),
            {"is_open": False},
            format="json",
        )
        self.assertEqual(toggle_own_resp.status_code, status.HTTP_200_OK)
        self.assertFalse(toggle_own_resp.data["is_open"])

        other_canteen_resp = self.client.patch(
            reverse("canteens:canteen-status", args=[self.canteen_a2.id]),
            {"is_open": False},
            format="json",
        )
        self.assertEqual(other_canteen_resp.status_code, status.HTTP_403_FORBIDDEN)

        self.client.force_authenticate(user=self.uni_admin_b)
        cross_uni_resp = self.client.patch(
            reverse("canteens:canteen-detail-update", args=[self.canteen_a1.id]),
            {"name": "Hijacked"},
            format="json",
        )
        self.assertEqual(cross_uni_resp.status_code, status.HTTP_403_FORBIDDEN)

        self.uni_admin_a.suspended_until = timezone.now() + timedelta(hours=2)
        self.uni_admin_a.save(update_fields=["suspended_until"])
        self.client.force_authenticate(user=self.uni_admin_a)
        suspended_resp = self.client.patch(
            reverse("canteens:canteen-status", args=[self.canteen_a2.id]),
            {"is_open": False},
            format="json",
        )
        self.assertEqual(suspended_resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_assign_canteen_admin_creates_audit_log_and_enforces_tenant(self):
        self.client.force_authenticate(user=self.uni_admin_a)
        assign_url = reverse("canteens:canteen-assign-admin", args=[self.canteen_a2.id])

        ok_resp = self.client.post(
            assign_url,
            {"target_user_id": str(self.unassigned_canteen_admin_a.id)},
            format="json",
        )
        self.assertEqual(ok_resp.status_code, status.HTTP_200_OK)
        self.unassigned_canteen_admin_a.refresh_from_db()
        self.assertEqual(self.unassigned_canteen_admin_a.canteen_id, self.canteen_a2.id)

        audit_exists = AdminProvisioningAuditLog.objects.filter(
            actor=self.uni_admin_a,
            target_user=self.unassigned_canteen_admin_a,
            tenant=self.tenant_a,
            assigned_role=UserRole.CANTEEN_ADMIN,
            canteen_id=self.canteen_a2.id,
        ).exists()
        self.assertTrue(audit_exists)

        wrong_role_resp = self.client.post(
            assign_url,
            {"target_user_id": str(self.student_a.id)},
            format="json",
        )
        self.assertEqual(wrong_role_resp.status_code, status.HTTP_400_BAD_REQUEST)

        cross_canteen_url = reverse("canteens:canteen-assign-admin", args=[self.canteen_b1.id])
        cross_resp = self.client.post(
            cross_canteen_url,
            {"target_user_id": str(self.unassigned_canteen_admin_a.id)},
            format="json",
        )
        self.assertEqual(cross_resp.status_code, status.HTTP_403_FORBIDDEN)

        self.client.force_authenticate(user=self.canteen_admin_a1)
        forbidden_resp = self.client.post(
            assign_url,
            {"target_user_id": str(self.unassigned_canteen_admin_a.id)},
            format="json",
        )
        self.assertEqual(forbidden_resp.status_code, status.HTTP_403_FORBIDDEN)
