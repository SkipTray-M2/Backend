from datetime import time
from decimal import Decimal
import uuid

from django.contrib.auth import get_user_model
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from canteens.models import Canteen  # pyright: ignore[reportMissingImports]
from orders.models import Order, OrderStatus  # pyright: ignore[reportMissingImports]
from payments.models import PaymentProvider, PaymentStatus, PaymentTransaction, RefundRecord
from payments.services import compute_payment_signature
from tenants.models import Tenant  # pyright: ignore[reportMissingImports]

User = get_user_model()


@override_settings(PAYMENT_WEBHOOK_SECRET="test-webhook-secret")
class PaymentsModuleAPITests(APITestCase):
    def setUp(self):
        self.tenant = Tenant.objects.create(name="SkipTray University", slug="skiptray-uni")
        self.other_tenant = Tenant.objects.create(name="Other University", slug="other-uni")

        self.canteen = Canteen.objects.create(
            tenant=self.tenant,
            name="Main Canteen",
            opening_time=time(8, 0),
            closing_time=time(22, 0),
        )
        self.other_canteen = Canteen.objects.create(
            tenant=self.tenant,
            name="North Canteen",
            opening_time=time(8, 0),
            closing_time=time(22, 0),
        )

        self.student = User.objects.create_user(
            email="student@uni.edu",
            password="password123",
            full_name="Student One",
            role="STUDENT",
            tenant=self.tenant,
        )
        self.other_student = User.objects.create_user(
            email="other@uni.edu",
            password="password123",
            full_name="Student Two",
            role="STUDENT",
            tenant=self.tenant,
        )
        self.canteen_admin = User.objects.create_user(
            email="cadmin@uni.edu",
            password="password123",
            full_name="Canteen Admin",
            role="CANTEEN_ADMIN",
            tenant=self.tenant,
            canteen_id=self.canteen.id,
        )
        self.wrong_canteen_admin = User.objects.create_user(
            email="wrongcadmin@uni.edu",
            password="password123",
            full_name="Wrong Canteen Admin",
            role="CANTEEN_ADMIN",
            tenant=self.tenant,
            canteen_id=self.other_canteen.id,
        )
        self.uni_admin = User.objects.create_user(
            email="uniadmin@uni.edu",
            password="password123",
            full_name="Uni Admin",
            role="UNI_ADMIN",
            tenant=self.tenant,
        )
        self.other_tenant_admin = User.objects.create_user(
            email="otheradmin@other.edu",
            password="password123",
            full_name="Other Tenant Admin",
            role="UNI_ADMIN",
            tenant=self.other_tenant,
        )

        self.order = Order.objects.create(
            order_number="ORD-1001",
            tenant=self.tenant,
            canteen=self.canteen,
            user=self.student,
            status=OrderStatus.PENDING_PAYMENT,
            subtotal_amount=Decimal("120.00"),
            total_amount=Decimal("120.00"),
            is_paid=False,
            pickup_token="PK-101",
        )

    def _auth_headers(self, tenant=None):
        active_tenant = tenant or self.tenant
        return {"HTTP_X_TENANT_SLUG": active_tenant.slug}

    def test_initiate_payment_success(self):
        self.client.force_authenticate(user=self.student)
        response = self.client.post(
            "/api/payments/initiate/",
            {"order_id": str(self.order.id), "provider": PaymentProvider.RAZORPAY},
            format="json",
            **self._auth_headers(),
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertIn("gateway_order_id", response.data)
        self.assertEqual(response.data["currency"], "INR")
        self.assertEqual(Decimal(str(response.data["amount"])), Decimal("120.00"))
        self.assertEqual(PaymentTransaction.objects.filter(order=self.order).count(), 1)

    def test_initiate_payment_rejects_non_owner(self):
        self.client.force_authenticate(user=self.other_student)
        response = self.client.post(
            "/api/payments/initiate/",
            {"order_id": str(self.order.id)},
            format="json",
            **self._auth_headers(),
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_verify_payment_valid_and_invalid_hmac_signature(self):
        tx = PaymentTransaction.objects.create(
            tenant=self.tenant,
            order=self.order,
            user=self.student,
            provider=PaymentProvider.RAZORPAY,
            gateway_order_id="gw_ord_verify_001",
            amount=self.order.total_amount,
            status=PaymentStatus.INITIATED,
        )

        self.client.force_authenticate(user=self.student)

        # Invalid signature should fail
        bad_resp = self.client.post(
            "/api/payments/verify/",
            {
                "gateway_order_id": tx.gateway_order_id,
                "gateway_payment_id": "gw_pay_001",
                "signature": "invalid-signature",
            },
            format="json",
            **self._auth_headers(),
        )
        self.assertEqual(bad_resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.order.refresh_from_db()
        self.assertFalse(self.order.is_paid)
        self.assertEqual(self.order.status, OrderStatus.PENDING_PAYMENT)

        # Valid HMAC signature should capture payment and transition order to PLACED
        valid_sig = compute_payment_signature(tx.gateway_order_id, "gw_pay_001")
        good_resp = self.client.post(
            "/api/payments/verify/",
            {
                "gateway_order_id": tx.gateway_order_id,
                "gateway_payment_id": "gw_pay_001",
                "signature": valid_sig,
            },
            format="json",
            **self._auth_headers(),
        )
        self.assertEqual(good_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(good_resp.data["status"], PaymentStatus.SUCCESS)
        self.assertEqual(good_resp.data["order_number"], "ORD-1001")
        self.assertEqual(good_resp.data["pickup_token"], "PK-101")

        self.order.refresh_from_db()
        tx.refresh_from_db()
        self.assertTrue(self.order.is_paid)
        self.assertEqual(self.order.status, OrderStatus.PLACED)
        self.assertEqual(tx.status, PaymentStatus.SUCCESS)

    def test_webhook_idempotent_replay(self):
        tx = PaymentTransaction.objects.create(
            tenant=self.tenant,
            order=self.order,
            user=self.student,
            provider=PaymentProvider.MOCK_UPI,
            gateway_order_id="gw_ord_webhook_001",
            amount=self.order.total_amount,
            status=PaymentStatus.INITIATED,
        )
        sig = compute_payment_signature(tx.gateway_order_id, "gw_pay_wh_001")
        payload = {
            "gateway_order_id": tx.gateway_order_id,
            "gateway_payment_id": "gw_pay_wh_001",
            "signature": sig,
        }

        # Unauthenticated AllowAny webhook call #1
        resp1 = self.client.post("/api/payments/webhook/", payload, format="json")
        self.assertEqual(resp1.status_code, status.HTTP_200_OK)
        self.assertEqual(resp1.data["status"], PaymentStatus.SUCCESS)

        # Idempotent replay #2
        resp2 = self.client.post("/api/payments/webhook/", payload, format="json")
        self.assertEqual(resp2.status_code, status.HTTP_200_OK)
        self.assertEqual(resp2.data["status"], PaymentStatus.SUCCESS)
        self.assertEqual(resp2.data["gateway_payment_id"], "gw_pay_wh_001")

        self.order.refresh_from_db()
        self.assertTrue(self.order.is_paid)
        self.assertEqual(self.order.status, OrderStatus.PLACED)

    def test_refund_authorization_and_lifecycle(self):
        tx = PaymentTransaction.objects.create(
            tenant=self.tenant,
            order=self.order,
            user=self.student,
            provider=PaymentProvider.RAZORPAY,
            gateway_order_id="gw_ord_refund_001",
            gateway_payment_id="gw_pay_refund_001",
            amount=self.order.total_amount,
            status=PaymentStatus.SUCCESS,
        )
        self.order.is_paid = True
        self.order.status = OrderStatus.CANCELLED
        self.order.save(update_fields=["is_paid", "status"])

        url = f"/api/payments/orders/{self.order.id}/refund/"

        # Customer cannot refund
        self.client.force_authenticate(user=self.student)
        resp_student = self.client.post(url, {"reason": "Changed mind"}, format="json", **self._auth_headers())
        self.assertEqual(resp_student.status_code, status.HTTP_403_FORBIDDEN)

        # Canteen admin of different canteen cannot refund
        self.client.force_authenticate(user=self.wrong_canteen_admin)
        resp_wrong_cadmin = self.client.post(url, {"reason": "Item out of stock"}, format="json", **self._auth_headers())
        self.assertEqual(resp_wrong_cadmin.status_code, status.HTTP_403_FORBIDDEN)

        # UNI_ADMIN of different tenant cannot refund
        self.client.force_authenticate(user=self.other_tenant_admin)
        resp_other_tenant = self.client.post(url, {"reason": "Cross-tenant test"}, format="json", **self._auth_headers())
        self.assertEqual(resp_other_tenant.status_code, status.HTTP_403_FORBIDDEN)

        # Assigned CANTEEN_ADMIN can refund cancelled & paid order
        self.client.force_authenticate(user=self.canteen_admin)
        resp_ok = self.client.post(url, {"reason": "Item unavailable"}, format="json", **self._auth_headers())
        self.assertEqual(resp_ok.status_code, status.HTTP_200_OK)
        self.assertEqual(resp_ok.data["status"], PaymentStatus.REFUNDED)

        tx.refresh_from_db()
        self.assertEqual(tx.status, PaymentStatus.REFUNDED)
        self.assertTrue(RefundRecord.objects.filter(transaction=tx, initiated_by=self.canteen_admin).exists())

    def test_list_user_payment_history_scoped_to_tenant(self):
        PaymentTransaction.objects.create(
            tenant=self.tenant,
            order=self.order,
            user=self.student,
            gateway_order_id=f"gw_ord_{uuid.uuid4().hex[:8]}",
            amount=Decimal("120.00"),
            status=PaymentStatus.SUCCESS,
        )
        other_order = Order.objects.create(
            order_number="ORD-2001",
            tenant=self.other_tenant,
            canteen=self.canteen,
            user=self.student,
            status=OrderStatus.PLACED,
            subtotal_amount=Decimal("80.00"),
            total_amount=Decimal("80.00"),
            is_paid=True,
            pickup_token="PK-201",
        )
        PaymentTransaction.objects.create(
            tenant=self.other_tenant,
            order=other_order,
            user=self.student,
            gateway_order_id=f"gw_ord_{uuid.uuid4().hex[:8]}",
            amount=Decimal("80.00"),
            status=PaymentStatus.SUCCESS,
        )

        self.client.force_authenticate(user=self.student)
        response = self.client.get("/api/payments/history/", **self._auth_headers(self.tenant))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(response.data), 1)
        self.assertEqual(response.data[0]["order_number"], "ORD-1001")

    def test_verify_payment_rejects_non_owner_and_amount_mismatch(self):
        tx = PaymentTransaction.objects.create(
            tenant=self.tenant,
            order=self.order,
            user=self.student,
            provider=PaymentProvider.RAZORPAY,
            gateway_order_id="gw_ord_sec_001",
            amount=self.order.total_amount,
            status=PaymentStatus.INITIATED,
        )
        valid_sig = compute_payment_signature(tx.gateway_order_id, "gw_pay_sec_001")

        # Non-owner cannot verify another user's payment
        self.client.force_authenticate(user=self.other_student)
        non_owner_resp = self.client.post(
            "/api/payments/verify/",
            {
                "gateway_order_id": tx.gateway_order_id,
                "gateway_payment_id": "gw_pay_sec_001",
                "signature": valid_sig,
            },
            format="json",
            **self._auth_headers(),
        )
        self.assertEqual(non_owner_resp.status_code, status.HTTP_403_FORBIDDEN)

        # Owner with tampered amount in raw_payload is rejected
        self.client.force_authenticate(user=self.student)
        tamper_resp = self.client.post(
            "/api/payments/verify/",
            {
                "gateway_order_id": tx.gateway_order_id,
                "gateway_payment_id": "gw_pay_sec_001",
                "signature": valid_sig,
                "raw_payload": {"amount": "1.00", "currency": "INR"},
            },
            format="json",
            **self._auth_headers(),
        )
        self.assertEqual(tamper_resp.status_code, status.HTTP_400_BAD_REQUEST)

    @override_settings(PAYMENT_WEBHOOK_SECRET=None)
    def test_webhook_fails_closed_without_secret(self):
        resp = self.client.post(
            "/api/payments/webhook/",
            {
                "gateway_order_id": "gw_ord_missing_secret",
                "gateway_payment_id": "gw_pay_001",
                "signature": "abc",
            },
            format="json",
        )
        self.assertIn(resp.status_code, {status.HTTP_400_BAD_REQUEST, status.HTTP_404_NOT_FOUND})
