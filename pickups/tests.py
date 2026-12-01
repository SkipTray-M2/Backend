from datetime import time, timedelta
from decimal import Decimal

from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from accounts.models import User, UserRole
from canteens.models import Canteen
from orders.models import Order
from pickups.models import PickupAction, PickupAuditLog, PickupToken, PickupTokenStatus
from tenants.models import Tenant


class PickupsModuleAPITests(APITestCase):
    def setUp(self):
        self.tenant_a = Tenant.objects.create(name="Alpha University", slug="alpha-uni")
        self.tenant_b = Tenant.objects.create(name="Beta Institute", slug="beta-inst")

        self.canteen_a = Canteen.objects.create(
            tenant=self.tenant_a,
            name="Main Commons",
            location_block="Block A",
            is_open=True,
            opening_time=time(8, 0),
            closing_time=time(22, 0),
            is_active=True,
        )
        self.canteen_b = Canteen.objects.create(
            tenant=self.tenant_b,
            name="Beta Cafe",
            location_block="North Wing",
            is_open=True,
            opening_time=time(8, 0),
            closing_time=time(22, 0),
            is_active=True,
        )

        self.staff_a = User.objects.create_user(
            email="staff.a@alpha.edu",
            password="Password123!",
            full_name="Alice Staff",
            role=UserRole.STAFF,
            tenant=self.tenant_a,
            canteen_id=self.canteen_a.id,
            is_active=True,
        )
        self.uni_admin_a = User.objects.create_user(
            email="admin.a@alpha.edu",
            password="Password123!",
            full_name="Alan UniAdmin",
            role=UserRole.UNI_ADMIN,
            tenant=self.tenant_a,
            is_active=True,
        )
        self.student_a = User.objects.create_user(
            email="student.a@alpha.edu",
            password="Password123!",
            full_name="Sam Student",
            role=UserRole.STUDENT,
            tenant=self.tenant_a,
            is_active=True,
        )
        self.other_student_a = User.objects.create_user(
            email="student2.a@alpha.edu",
            password="Password123!",
            full_name="Other Student",
            role=UserRole.STUDENT,
            tenant=self.tenant_a,
            is_active=True,
        )
        self.staff_b = User.objects.create_user(
            email="staff.b@beta.edu",
            password="Password123!",
            full_name="Bob BetaStaff",
            role=UserRole.STAFF,
            tenant=self.tenant_b,
            canteen_id=self.canteen_b.id,
            is_active=True,
        )

        self.ready_order = Order.objects.create(
            tenant=self.tenant_a,
            canteen=self.canteen_a,
            user=self.student_a,
            order_number="ORD-A-1001",
            status="READY_FOR_PICKUP",
            subtotal_amount=Decimal("120.00"),
            total_amount=Decimal("120.00"),
            pickup_token="ORD-PICKUP-A-1001",  # gitleaks:allow
        )
        self.preparing_order = Order.objects.create(
            tenant=self.tenant_a,
            canteen=self.canteen_a,
            user=self.student_a,
            order_number="ORD-A-1002",
            status="PREPARING",
            subtotal_amount=Decimal("85.00"),
            total_amount=Decimal("85.00"),
            pickup_token="ORD-PICKUP-A-1002",  # gitleaks:allow
        )

    def test_issue_pickup_token_succeeds_for_ready_order_and_logs_audit(self):
        self.client.force_authenticate(user=self.staff_a)
        url = reverse("pickups:issue-token", kwargs={"order_id": self.ready_order.id})

        response = self.client.post(url, {"ttl_minutes": 20}, format="json")

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(len(response.data["otp_code"]), 6)
        self.assertTrue(response.data["qr_payload"].startswith("stp1:"))
        self.assertEqual(response.data["status"], PickupTokenStatus.ACTIVE)

        token = PickupToken.objects.get(order=self.ready_order)
        self.assertEqual(token.tenant_id, self.tenant_a.id)
        self.assertEqual(token.canteen_id, self.canteen_a.id)

        audit = PickupAuditLog.objects.get(pickup_token=token, action=PickupAction.ISSUED)
        self.assertEqual(audit.actor_id, self.staff_a.id)

    def test_issue_pickup_token_rejects_non_ready_order(self):
        self.client.force_authenticate(user=self.staff_a)
        url = reverse("pickups:issue-token", kwargs={"order_id": self.preparing_order.id})

        response = self.client.post(url, {}, format="json")

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(PickupToken.objects.filter(order=self.preparing_order).exists())

    def test_student_retrieves_own_token_and_cannot_access_others(self):
        self.client.force_authenticate(user=self.staff_a)
        issue_url = reverse("pickups:issue-token", kwargs={"order_id": self.ready_order.id})
        self.client.post(issue_url, {}, format="json")

        my_token_url = reverse("pickups:my-token", kwargs={"order_id": self.ready_order.id})

        # Owner succeeds
        self.client.force_authenticate(user=self.student_a)
        resp_owner = self.client.get(my_token_url)
        self.assertEqual(resp_owner.status_code, status.HTTP_200_OK)
        self.assertEqual(str(resp_owner.data["order"]), str(self.ready_order.id))

        # Another student in same tenant is denied
        self.client.force_authenticate(user=self.other_student_a)
        resp_other = self.client.get(my_token_url)
        self.assertEqual(resp_other.status_code, status.HTTP_403_FORBIDDEN)

    def test_expired_otp_is_rejected_and_logged_on_verification(self):
        self.client.force_authenticate(user=self.staff_a)
        issue_url = reverse("pickups:issue-token", kwargs={"order_id": self.ready_order.id})
        self.client.post(issue_url, {}, format="json")

        token = PickupToken.objects.get(order=self.ready_order)
        token.expires_at = timezone.now() - timedelta(minutes=1)
        token.save(update_fields=["expires_at"])

        verify_url = reverse("pickups:verify-token")
        response = self.client.post(
            verify_url,
            {"canteen_id": str(self.canteen_a.id), "otp_code": token.otp_code},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        token.refresh_from_db()
        self.assertEqual(token.status, PickupTokenStatus.EXPIRED)

        self.ready_order.refresh_from_db()
        self.assertEqual(self.ready_order.status, "READY_FOR_PICKUP")

        self.assertTrue(
            PickupAuditLog.objects.filter(
                pickup_token=token,
                action=PickupAction.EXPIRED,
            ).exists()
        )

    def test_valid_counter_verification_marks_token_verified_and_order_completed(self):
        self.client.force_authenticate(user=self.staff_a)
        issue_url = reverse("pickups:issue-token", kwargs={"order_id": self.ready_order.id})
        issue_resp = self.client.post(issue_url, {}, format="json")
        otp_code = issue_resp.data["otp_code"]

        # Queue shows active token before verification
        queue_url = reverse("pickups:canteen-queue", kwargs={"canteen_id": self.canteen_a.id})
        queue_before = self.client.get(queue_url)
        self.assertEqual(queue_before.status_code, status.HTTP_200_OK)
        self.assertEqual(len(queue_before.data), 1)

        # Verify at counter
        verify_url = reverse("pickups:verify-token")
        verify_resp = self.client.post(
            verify_url,
            {"canteen_id": str(self.canteen_a.id), "otp_code": otp_code},
            format="json",
        )
        self.assertEqual(verify_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(verify_resp.data["status"], PickupTokenStatus.VERIFIED)

        token = PickupToken.objects.get(order=self.ready_order)
        self.assertEqual(token.verified_by_id, self.staff_a.id)
        self.assertIsNotNone(token.verified_at)

        self.ready_order.refresh_from_db()
        self.assertEqual(self.ready_order.status, "COMPLETED")

        self.assertTrue(
            PickupAuditLog.objects.filter(
                pickup_token=token,
                action=PickupAction.VERIFIED,
                actor=self.staff_a,
            ).exists()
        )

        # Queue is now empty
        queue_after = self.client.get(queue_url)
        self.assertEqual(len(queue_after.data), 0)

        # Replay verification is rejected and logged as FAILED_ATTEMPT
        replay_resp = self.client.post(
            verify_url,
            {"canteen_id": str(self.canteen_a.id), "otp_code": otp_code},
            format="json",
        )
        self.assertEqual(replay_resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertTrue(
            PickupAuditLog.objects.filter(
                pickup_token=token,
                action=PickupAction.FAILED_ATTEMPT,
            ).exists()
        )

    def test_cross_tenant_isolation_blocks_issue_verify_and_queue(self):
        # Staff from Tenant B attempts to issue token for Tenant A's order
        self.client.force_authenticate(user=self.staff_b)
        issue_url = reverse("pickups:issue-token", kwargs={"order_id": self.ready_order.id})
        resp_issue = self.client.post(issue_url, {}, format="json")
        self.assertIn(resp_issue.status_code, (status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND))

        # Tenant A issues token legitimately
        self.client.force_authenticate(user=self.staff_a)
        issue_resp = self.client.post(issue_url, {}, format="json")
        otp_code = issue_resp.data["otp_code"]

        # Staff B attempts to verify against Tenant A's canteen
        self.client.force_authenticate(user=self.staff_b)
        verify_url = reverse("pickups:verify-token")
        resp_verify = self.client.post(
            verify_url,
            {"canteen_id": str(self.canteen_a.id), "otp_code": otp_code},
            format="json",
        )
        self.assertIn(resp_verify.status_code, (status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND))

        # Staff B attempts to inspect Tenant A's queue
        queue_url = reverse("pickups:canteen-queue", kwargs={"canteen_id": self.canteen_a.id})
        resp_queue = self.client.get(queue_url)
        self.assertIn(resp_queue.status_code, (status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND))