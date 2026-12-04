"""Unit and API integration tests for Push Notifications & Device Registration (PRD 1B — Dev 2)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone as dt_timezone
import io
import json
import logging
import re
from unittest.mock import MagicMock, patch
from urllib import error
import uuid

from django.db import connection
from django.test import SimpleTestCase, override_settings
import jwt
from rest_framework import status
from rest_framework.test import APITestCase

from application.notifications.dispatch_push import DispatchOrderNotification, is_valid_push_token
from infrastructure.notifications.expo_push_adapter import ExpoPushAdapter
from infrastructure.persistence.models import (
    PublicCanteen,
    PublicProfile,
    PublicTenant,
    PublicTenantSettings,
    PublicUserDevice,
    PublicUserNotification,
)
from interface.v1.tests import TEST_JWT_SECRET, _build_ddl_statements


def _make_jwt(user_id: uuid.UUID, email: str = "student@alpha.edu") -> str:
    now = datetime.now(dt_timezone.utc)
    payload = {
        "sub": str(user_id),
        "email": email,
        "aud": "authenticated",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(hours=1)).timestamp()),
    }
    return jwt.encode(payload, TEST_JWT_SECRET, algorithm="HS256")


class _TrackingUoW:
    def __init__(self) -> None:
        self.entered = 0

    def __enter__(self) -> _TrackingUoW:
        self.entered += 1
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        pass


class _InMemoryNotificationRepo:
    def __init__(self, tokens: list[str]) -> None:
        self.tokens = tokens
        self.notifications: list[dict] = []

    def create_notification(
        self,
        *,
        user_id: uuid.UUID,
        order_id: uuid.UUID | None,
        order_number: int | None,
        status: str,
        title: str,
        message: str,
    ) -> dict:
        row = {
            "id": f"notif_{uuid.uuid4().hex}",
            "user_id": user_id,
            "order_id": order_id,
            "order_number": order_number,
            "status": status,
            "title": title,
            "message": message,
        }
        self.notifications.append(row)
        return row

    def list_user_device_tokens(self, *, user_id: uuid.UUID) -> list[str]:
        return list(self.tokens)


class DispatchOrderNotificationAndAdapterTests(SimpleTestCase):
    def test_dispatch_creates_notif_pk_filters_tokens_and_never_logs_secrets(self) -> None:
        user_id = uuid.uuid4()
        order_id = uuid.uuid4()
        secret_token = "ExponentPushToken[secret-device-token-123]"
        repo = _InMemoryNotificationRepo(
            [
                secret_token,
                secret_token,  # duplicate
                "   ",  # blank
                "bad token with spaces",
                "fcm_valid_token_abc",
            ]
        )
        push_gateway = MagicMock()
        uow = _TrackingUoW()

        svc = DispatchOrderNotification(repo, push_gateway, uow_factory=lambda: uow)
        result = svc.execute(
            user_id=user_id,
            order_id=order_id,
            order_number=17,
            status="READY",
            title="Order #17 Ready",
            message="Please collect at Counter 1.",
        )

        self.assertEqual(uow.entered, 1)
        self.assertEqual(len(repo.notifications), 1)
        self.assertRegex(result["notification"]["id"], r"^notif_[0-9a-f]{32}$")
        self.assertEqual(result["dispatched_count"], 2)

        push_gateway.send_push.assert_called_once_with(
            tokens=[secret_token, "fcm_valid_token_abc"],
            title="Order #17 Ready",
            body="Please collect at Counter 1.",
            data={"order_id": str(order_id), "status": "READY"},
        )

        # Provider failure does not raise and never logs sensitive tokens
        push_gateway.send_push.side_effect = RuntimeError(secret_token)
        with self.assertLogs("application.notifications.dispatch_push", level="WARNING") as logs:
            res_fail = svc.dispatch(
                user_id=user_id,
                order_id=order_id,
                order_number=17,
                status="READY",
                title="Order #17 Ready",
                message="Please collect.",
            )
        self.assertEqual(res_fail["dispatched_count"], 0)
        self.assertNotIn(secret_token, "\n".join(logs.output))

    def test_expo_push_adapter_handles_expo_fcm_ticket_errors_and_async_executor(self) -> None:
        expo_tok = "ExponentPushToken[unit-test-token]"
        fcm_tok = "fcm-device-token-xyz"
        fcm_secret = "super-secret-fcm-key"

        adapter = ExpoPushAdapter(
            push_url="https://exp.host/--/api/v2/push/send",
            fcm_url="https://fcm.googleapis.com/fcm/send",
            fcm_server_key=fcm_secret,
            async_dispatch=False,
        )

        fake_resp = MagicMock()
        fake_resp.status = 200
        fake_resp.read.return_value = json.dumps(
            {"data": [{"status": "error", "details": {"error": "DeviceNotRegistered"}}]}
        ).encode("utf-8")
        fake_resp.__enter__.return_value = fake_resp
        fake_resp.__exit__.return_value = False

        with (
            patch("infrastructure.notifications.expo_push_adapter.request.urlopen", return_value=fake_resp) as mock_open,
            self.assertLogs("infrastructure.notifications.expo_push_adapter", level="WARNING") as logs,
        ):
            adapter.send_push(
                tokens=[expo_tok, fcm_tok, "invalid token"],
                title="Order Ready",
                body="Pickup now",
                data={"order_id": "123"},
            )

        self.assertEqual(mock_open.call_count, 2)
        joined_logs = "\n".join(logs.output)
        self.assertIn("DeviceNotRegistered", joined_logs)
        self.assertNotIn(expo_tok, joined_logs)
        self.assertNotIn(fcm_tok, joined_logs)
        self.assertNotIn(fcm_secret, joined_logs)

        # Network/HTTP failure is caught safely without raising or leaking secrets/tokens
        http_err = error.HTTPError("https://exp.host", 502, "Bad Gateway", {}, io.BytesIO(b""))
        with (
            patch("infrastructure.notifications.expo_push_adapter.request.urlopen", side_effect=http_err),
            self.assertLogs("infrastructure.notifications.expo_push_adapter", level="WARNING") as err_logs,
        ):
            adapter.send_push(tokens=[expo_tok], title="Ready", body="Now")
        self.assertNotIn(expo_tok, "\n".join(err_logs.output))

        # Async mode submits to background executor
        async_adapter = ExpoPushAdapter(
            push_url="https://exp.host/--/api/v2/push/send",
            async_dispatch=True,
        )
        with patch("infrastructure.notifications.expo_push_adapter._PUSH_EXECUTOR.submit") as mock_submit:
            async_adapter.send_push(tokens=[expo_tok], title="Async", body="Msg")
            mock_submit.assert_called_once()

        self.assertFalse(is_valid_push_token("has space"))
        self.assertFalse(is_valid_push_token("has\nnewline"))
        self.assertTrue(is_valid_push_token(expo_tok))


@override_settings(
    SUPABASE_JWT_SECRET=TEST_JWT_SECRET,
    SUPABASE_URL="",
    SECURE_SSL_REDIRECT=False,
)
class DeviceRegistrationAndNotificationAPITests(APITestCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        is_postgres = connection.vendor == "postgresql"
        with connection.cursor() as cursor:
            for stmt in _build_ddl_statements(is_postgres):
                cursor.execute(stmt)

    def setUp(self) -> None:
        self.tenant_id = uuid.uuid4()
        self.student_id = uuid.uuid4()
        self.admin_id = uuid.uuid4()
        self.canteen_id = uuid.uuid4()

        self.tenant = PublicTenant.objects.create(id=self.tenant_id, name="Alpha U", slug="alpha-uni", is_active=True)
        PublicTenantSettings.objects.create(id=uuid.uuid4(), tenant=self.tenant, display_name="Alpha")
        PublicCanteen.objects.create(id=self.canteen_id, tenant_id=self.tenant_id, name="Main", is_active=True)

        PublicProfile.objects.create(
            id=self.student_id, name="Student", role="STUDENT", tenant_id=self.tenant_id, must_change_password=False
        )
        PublicProfile.objects.create(
            id=self.admin_id,
            name="Admin",
            role="CANTEEN_ADMIN",
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            must_change_password=False,
        )

        self.student_headers = {
            "HTTP_AUTHORIZATION": f"Bearer {_make_jwt(self.student_id, 's@alpha.edu')}",
            "HTTP_X_TENANT_SLUG": "alpha-uni",
        }
        self.admin_headers = {
            "HTTP_AUTHORIZATION": f"Bearer {_make_jwt(self.admin_id, 'a@alpha.edu')}",
            "HTTP_X_TENANT_SLUG": "alpha-uni",
        }

    def tearDown(self) -> None:
        for model in (
            PublicUserNotification,
            PublicUserDevice,
            PublicCanteen,
            PublicProfile,
            PublicTenantSettings,
            PublicTenant,
        ):
            model.objects.all().delete()

    def test_register_device_validation_idempotency_and_rbac(self) -> None:
        token = "ExponentPushToken[device-abc-123]"
        r_ios = self.client.post(
            "/api/v1/accounts/devices",
            {"push_token": token, "platform": "IOS"},
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r_ios.status_code, status.HTTP_200_OK)
        self.assertEqual(r_ios.data["platform"], "IOS")
        self.assertEqual(PublicUserDevice.objects.filter(user_id=self.student_id).count(), 1)

        # Re-registering same token updates without creating a duplicate row
        r_dup = self.client.post(
            "/api/v1/accounts/devices",
            {"push_token": token, "platform": "ANDROID"},
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r_dup.status_code, status.HTTP_200_OK)
        self.assertEqual(r_dup.data["platform"], "ANDROID")
        self.assertEqual(PublicUserDevice.objects.filter(user_id=self.student_id).count(), 1)

        # Invalid platform or malformed token -> 400
        for bad_payload in (
            {"push_token": token, "platform": "WEB"},
            {"push_token": "   ", "platform": "IOS"},
            {"push_token": "bad token spaces", "platform": "ANDROID"},
            {"push_token": "x" * 513, "platform": "IOS"},
        ):
            r_bad = self.client.post("/api/v1/accounts/devices", bad_payload, format="json", **self.student_headers)
            self.assertEqual(r_bad.status_code, status.HTTP_400_BAD_REQUEST)

        # Unauthenticated -> 401; non-consumer -> 403
        r_unauth = self.client.post(
            "/api/v1/accounts/devices", {"push_token": token, "platform": "IOS"}, format="json"
        )
        self.assertEqual(r_unauth.status_code, status.HTTP_401_UNAUTHORIZED)

        r_admin = self.client.post(
            "/api/v1/accounts/devices",
            {"push_token": token, "platform": "IOS"},
            format="json",
            **self.admin_headers,
        )
        self.assertEqual(r_admin.status_code, status.HTTP_403_FORBIDDEN)
