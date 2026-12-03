from datetime import time, timedelta
import json

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.models import User, UserRole
from canteens.models import Canteen, InventoryProduct, MenuItem
from orders.domain.exceptions import InvalidOrderTransitionException
from orders.domain.otp import hash_otp, verify_otp_digest
from orders.domain.state_machine import validate_transition
from orders.models import (
    OTPChallengeStatus,
    Order,
    OrderCollectionOverride,
    OrderDelayLog,
    OrderItem,
    OrderOTPChallenge,
    OrderSecurityAuditLog,
    OrderStatus,
    SecurityAuditAction,
    UserNotification,
)
from tenants.models import Tenant


def auth_client(user: User) -> APIClient:
    client = APIClient()
    refresh = RefreshToken.for_user(user)
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {str(refresh.access_token)}")
    return client


class PRD2BKitchenCounterTests(TestCase):
    def setUp(self):
        self.tenant = Tenant.objects.create(name="Uni", slug="uni", is_active=True)
        self.canteen_a = Canteen.objects.create(
            tenant=self.tenant,
            name="Canteen A",
            opening_time=time(8, 0),
            closing_time=time(20, 0),
        )
        self.canteen_b = Canteen.objects.create(
            tenant=self.tenant,
            name="Canteen B",
            opening_time=time(8, 0),
            closing_time=time(20, 0),
        )
        self.staff_a = User.objects.create_user(
            email="staffa@uni.edu",
            password="Pass1234!",
            full_name="Staff A",
            role=UserRole.STAFF,
            tenant=self.tenant,
            canteen_id=self.canteen_a.id,
        )
        self.staff_b = User.objects.create_user(
            email="staffb@uni.edu",
            password="Pass1234!",
            full_name="Staff B",
            role=UserRole.STAFF,
            tenant=self.tenant,
            canteen_id=self.canteen_b.id,
        )
        self.canteen_admin_a = User.objects.create_user(
            email="admina@uni.edu",
            password="Pass1234!",
            full_name="Admin A",
            role=UserRole.CANTEEN_ADMIN,
            tenant=self.tenant,
            canteen_id=self.canteen_a.id,
        )
        self.student = User.objects.create_user(
            email="student@uni.edu",
            password="Pass1234!",
            full_name="Student",
            role=UserRole.STUDENT,
            tenant=self.tenant,
        )
        self.item_a = MenuItem.objects.create(
            tenant=self.tenant,
            canteen=self.canteen_a,
            name="Masala Dosa",
            price=60,
        )
        self.inv_a = InventoryProduct.objects.create(menu_item=self.item_a, current_stock=5)

    def _create_order(self, *, status=OrderStatus.PLACED, canteen=None, otp="123456"):
        canteen = canteen or self.canteen_a
        order = Order.objects.create(
            tenant=self.tenant,
            canteen=canteen,
            user=self.student,
            status=status,
            slot_label="12:00-12:30",
            total_amount=60,
        )
        OrderItem.objects.create(
            order=order,
            menu_item=self.item_a,
            quantity=2,
            unit_price=60,
        )
        OrderOTPChallenge.objects.create(
            order=order,
            otp_hash=hash_otp(otp),
            status=OTPChallengeStatus.ACTIVE,
            expires_at=timezone.now() + timedelta(hours=1),
        )
        return order

    def test_domain_state_machine_and_otp_crypto(self):
        self.assertEqual(validate_transition("PLACED", "ACCEPTED"), "accepted_at")
        with self.assertRaises(InvalidOrderTransitionException):
            validate_transition("PLACED", "READY")
        with self.assertRaises(InvalidOrderTransitionException):
            validate_transition("READY", "COLLECTED", via_pickup_flow=False)

        digest = hash_otp("654321")
        self.assertTrue(verify_otp_digest("654321", digest))
        self.assertFalse(verify_otp_digest("000000", digest))

    def test_kitchen_queue_excludes_otp_hash_and_enforces_canteen_isolation(self):
        self._create_order(status=OrderStatus.ACCEPTED, canteen=self.canteen_a)
        client_a = auth_client(self.staff_a)
        resp = client_a.get("/api/v1/orders/kitchen-queue")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data["total_active"], 1)
        self.assertNotIn("otp_hash", json.dumps(resp.data))

        client_student = auth_client(self.student)
        self.assertEqual(client_student.get("/api/v1/orders/kitchen-queue").status_code, 403)

    def test_transition_reject_restores_stock_and_cross_canteen_blocked(self):
        order = self._create_order(status=OrderStatus.PLACED, canteen=self.canteen_a)
        # Cross-canteen staff blocked
        resp_b = auth_client(self.staff_b).patch(
            f"/api/v1/orders/{order.id}/status",
            {"status": "ACCEPTED"},
            format="json",
        )
        self.assertEqual(resp_b.status_code, 403)

        # Reject restores stock (5 -> 7)
        resp_a = auth_client(self.staff_a).patch(
            f"/api/v1/orders/{order.id}/status",
            {"status": "REJECTED", "cancellation_reason": "Out of batter"},
            format="json",
        )
        self.assertEqual(resp_a.status_code, 200)
        self.inv_a.refresh_from_db()
        self.assertEqual(self.inv_a.current_stock, 7)

    def test_batch_prepare_atomicity(self):
        o1 = self._create_order(status=OrderStatus.ACCEPTED, canteen=self.canteen_a)
        o2 = self._create_order(status=OrderStatus.PLACED, canteen=self.canteen_a)
        resp = auth_client(self.staff_a).post(
            "/api/v1/orders/batch-prepare",
            {"order_ids": [str(o1.id), str(o2.id)]},
            format="json",
        )
        self.assertEqual(resp.status_code, 409)
        o1.refresh_from_db()
        self.assertEqual(o1.status, OrderStatus.ACCEPTED)

        o2.status = OrderStatus.ACCEPTED
        o2.save()
        resp_ok = auth_client(self.staff_a).post(
            "/api/v1/orders/batch-prepare",
            {"order_ids": [str(o1.id), str(o2.id)]},
            format="json",
        )
        self.assertEqual(resp_ok.status_code, 200)
        o1.refresh_from_db()
        o2.refresh_from_db()
        self.assertEqual(o1.status, OrderStatus.PREPARING)
        self.assertEqual(o2.status, OrderStatus.PREPARING)

    def test_otp_verify_lockout_commit_and_canteen_admin_reset(self):
        order = self._create_order(status=OrderStatus.READY, canteen=self.canteen_a, otp="998877")
        client = auth_client(self.staff_a)

        for i in range(4):
            r = client.post(
                "/api/v1/orders/verify-pickup",
                {"order_id": str(order.id), "otp_code": "111111"},
                format="json",
            )
            self.assertEqual(r.status_code, 422)

        r5 = client.post(
            "/api/v1/orders/verify-pickup",
            {"order_id": str(order.id), "otp_code": "111111"},
            format="json",
        )
        self.assertEqual(r5.status_code, 423)
        challenge = OrderOTPChallenge.objects.get(order=order)
        self.assertEqual(challenge.attempts, 5)
        self.assertEqual(challenge.status, OTPChallengeStatus.LOCKED)

        # Staff cannot reset OTP
        self.assertEqual(
            client.post(f"/api/v1/orders/{order.id}/reset-otp", {"reason": "help"}, format="json").status_code,
            403,
        )

        # Canteen admin can reset OTP
        r_reset = auth_client(self.canteen_admin_a).post(
            f"/api/v1/orders/{order.id}/reset-otp",
            {"reason": "Verified student ID"},
            format="json",
        )
        self.assertEqual(r_reset.status_code, 200)
        challenge.refresh_from_db()
        self.assertEqual(challenge.attempts, 0)
        self.assertEqual(challenge.status, OTPChallengeStatus.ACTIVE)
        self.assertTrue(
            OrderSecurityAuditLog.objects.filter(
                order=order, action_type=SecurityAuditAction.MANUAL_LOCKOUT_RESET
            ).exists()
        )

        # Now valid OTP succeeds
        r_ok = client.post(
            "/api/v1/orders/verify-pickup",
            {"order_id": str(order.id), "otp_code": "998877"},
            format="json",
        )
        self.assertEqual(r_ok.status_code, 200)
        order.refresh_from_db()
        self.assertEqual(order.status, OrderStatus.COLLECTED)

    def test_manual_override_delay_alert_and_specials(self):
        order = self._create_order(status=OrderStatus.READY, canteen=self.canteen_a)
        client = auth_client(self.staff_a)

        self.assertEqual(
            client.post(f"/api/v1/orders/{order.id}/override-collection", {"reason": "abc"}, format="json").status_code,
            400,
        )
        self.assertEqual(
            client.post(
                f"/api/v1/orders/{order.id}/override-collection",
                {"reason": "Student phone died at counter"},
                format="json",
            ).status_code,
            200,
        )
        self.assertTrue(OrderCollectionOverride.objects.filter(order=order).exists())

        # Delay alert
        order2 = self._create_order(status=OrderStatus.PREPARING, canteen=self.canteen_a)
        r_delay = client.post(
            "/api/v1/orders/broadcast-delay",
            {"slot_label": "12:00-12:30", "delay_minutes": 10, "reason": "Oven maintenance"},
            format="json",
        )
        self.assertEqual(r_delay.status_code, 200)
        self.assertEqual(r_delay.data["affected_orders_count"], 1)
        self.assertTrue(OrderDelayLog.objects.filter(order=order2).exists())
        self.assertTrue(UserNotification.objects.filter(order=order2, notification_type="DELAY_ALERT").exists())

        # Specials & sold-out
        r_sp = client.patch(
            f"/api/v1/canteens/items/{self.item_a.id}/special",
            {"is_special": True, "special_tag": "Chef Special"},
            format="json",
        )
        self.assertEqual(r_sp.status_code, 200)
        r_so = client.patch(
            f"/api/v1/canteens/items/{self.item_a.id}/sold-out",
            {"is_sold_out": True},
            format="json",
        )
        self.assertEqual(r_so.status_code, 200)
        self.item_a.refresh_from_db()
        self.assertTrue(self.item_a.is_special)
        self.assertTrue(self.item_a.is_sold_out)
