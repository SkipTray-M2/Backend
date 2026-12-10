"""Tests for Unit 22 (PRD 5B): Tenant Deletion Supabase Auth Orphan Audit & Retry."""

from __future__ import annotations

import io
import uuid
from datetime import UTC, datetime
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

from django.db import connection
from django.test import SimpleTestCase, override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from domain.common.exceptions import UpstreamAuthException
from infrastructure.persistence.models import (
    PublicAuthOrphanAuditLog,
    PublicCanteen,
    PublicProfile,
    PublicTenant,
)
from infrastructure.supabase.client import SupabaseAdminClient
from interface.v1.container import build_use_cases
from interface.v1.tests import (
    TEST_JWT_SECRET,
    _build_ddl_statements,
    _make_supabase_jwt,
)


def _create_auth_orphan_table() -> None:
    is_pg = connection.vendor == "postgresql"
    uuid_t = "UUID" if is_pg else "TEXT"
    dt_t = "TIMESTAMPTZ" if is_pg else "TEXT"
    with connection.cursor() as cursor:
        cursor.execute(
            f"""
            CREATE TABLE IF NOT EXISTS auth_orphan_audit_log (
                id {uuid_t} PRIMARY KEY,
                auth_user_id {uuid_t} NOT NULL,
                tenant_id {uuid_t} NOT NULL,
                operation TEXT NOT NULL DEFAULT 'TENANT_DELETE_AUTH_CLEANUP',
                status TEXT NOT NULL DEFAULT 'FAILED',
                failure_reason TEXT NOT NULL DEFAULT '',
                attempt_count INTEGER NOT NULL DEFAULT 1,
                created_at {dt_t} NOT NULL,
                last_attempted_at {dt_t} NOT NULL,
                resolved_at {dt_t} NULL
            )
            """
        )


class SupabaseDeleteUserGatewayTests(SimpleTestCase):
    def test_delete_user_404_is_idempotent_and_500_raises_upstream_error(self) -> None:
        client = SupabaseAdminClient(
            supabase_url="https://example.supabase.co",
            service_role_key="secret_service_role_key_should_never_leak",
        )
        uid = uuid.uuid4()

        err_404 = HTTPError(
            url="https://example.supabase.co/auth/v1/admin/users/1",
            code=404,
            msg="Not Found",
            hdrs=None,
            fp=io.BytesIO(b"{}"),
        )
        with patch("infrastructure.supabase.client.urllib_request.urlopen", side_effect=err_404):
            client.delete_user(uid)

        err_500 = HTTPError(
            url="https://example.supabase.co/auth/v1/admin/users/1",
            code=500,
            msg="Internal Server Error",
            hdrs=None,
            fp=io.BytesIO(b"{}"),
        )
        with patch("infrastructure.supabase.client.urllib_request.urlopen", side_effect=err_500):
            with self.assertRaises(UpstreamAuthException):
                client.delete_user(uid)


@override_settings(
    SUPABASE_JWT_SECRET=TEST_JWT_SECRET,
    SUPABASE_URL="",
    SECURE_SSL_REDIRECT=False,
)
class TenantDeleteAuthOrphanAuditTests(APITestCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        is_pg = connection.vendor == "postgresql"
        with connection.cursor() as cursor:
            for ddl in _build_ddl_statements(is_pg):
                cursor.execute(ddl)
        _create_auth_orphan_table()

    @classmethod
    def tearDownClass(cls) -> None:
        is_pg = connection.vendor == "postgresql"
        cascade = " CASCADE" if is_pg else ""
        with connection.cursor() as cursor:
            cursor.execute(f"DROP TABLE IF EXISTS auth_orphan_audit_log{cascade}")
            for table in (
                "order_security_audit_log",
                "admin_provisioning_audit_log",
                "orders",
                "canteens",
                "profiles",
                "tenant_settings",
                "tenants",
            ):
                cursor.execute(f"DROP TABLE IF EXISTS {table}{cascade}")
        super().tearDownClass()

    def setUp(self) -> None:
        now = datetime.now(UTC)
        self.super_admin_id = uuid.uuid4()
        self.tenant = PublicTenant.objects.create(
            id=uuid.uuid4(),
            name="Orphan Test Uni",
            slug="orphan-test-uni",
            is_active=True,
            created_at=now,
        )
        self.canteen = PublicCanteen.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            name="Main Canteen",
            is_active=True,
        )
        PublicProfile.objects.create(
            id=self.super_admin_id,
            name="Super Admin",
            role="SUPER_ADMIN",
            tenant_id=None,
            must_change_password=False,
        )
        self.uni_admin_id = uuid.uuid4()
        self.student_id = uuid.uuid4()
        self.visitor_id = uuid.uuid4()
        self.canteen_admin_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=self.uni_admin_id,
            name="Uni Admin",
            role="UNI_ADMIN",
            tenant_id=self.tenant.id,
            must_change_password=False,
        )
        PublicProfile.objects.create(
            id=self.student_id,
            name="Student",
            role="STUDENT",
            tenant_id=self.tenant.id,
            must_change_password=False,
        )
        PublicProfile.objects.create(
            id=self.visitor_id,
            name="Visitor",
            role="VISITOR",
            tenant_id=self.tenant.id,
            must_change_password=False,
        )
        PublicProfile.objects.create(
            id=self.canteen_admin_id,
            name="Canteen Admin",
            role="CANTEEN_ADMIN",
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            must_change_password=False,
        )
        self.super_token = _make_supabase_jwt(self.super_admin_id, "super@skiptray.in")
        self.uni_token = _make_supabase_jwt(self.uni_admin_id, "uni@orphan.edu")
        self.student_token = _make_supabase_jwt(self.student_id, "stu@orphan.edu")
        self.visitor_token = _make_supabase_jwt(self.visitor_id, "vis@orphan.edu")
        self.canteen_token = _make_supabase_jwt(self.canteen_admin_id, "can@orphan.edu")

    def test_successful_tenant_deletion_creates_no_orphan_records(self) -> None:
        gateway = MagicMock()
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.super_token}")

        with patch("interface.v1.views.build_use_cases") as mock_builder:
            mock_builder.return_value = build_use_cases(auth_gateway=gateway)
            resp = self.client.delete(f"/api/v1/tenants/{self.tenant.id}")

        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        self.assertFalse(PublicTenant.objects.filter(id=self.tenant.id).exists())
        self.assertEqual(PublicAuthOrphanAuditLog.objects.count(), 0)
        self.assertEqual(gateway.delete_user.call_count, 4)

    def test_partial_auth_deletion_failure_attempts_all_users_and_records_only_failed(self) -> None:
        attempted: list[uuid.UUID] = []

        def delete_side_effect(uid: uuid.UUID) -> None:
            attempted.append(uid)
            if uid == self.uni_admin_id:
                raise UpstreamAuthException("502 Bad Gateway Bearer secret_should_redact")

        gateway = MagicMock()
        gateway.delete_user.side_effect = delete_side_effect
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.super_token}")

        with patch("interface.v1.views.build_use_cases") as mock_builder:
            mock_builder.return_value = build_use_cases(auth_gateway=gateway)
            resp = self.client.delete(f"/api/v1/tenants/{self.tenant.id}")

        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        self.assertFalse(PublicTenant.objects.filter(id=self.tenant.id).exists())
        self.assertEqual(
            set(attempted),
            {self.uni_admin_id, self.student_id, self.visitor_id, self.canteen_admin_id},
        )
        self.assertEqual(PublicAuthOrphanAuditLog.objects.count(), 1)
        orphan = PublicAuthOrphanAuditLog.objects.first()
        self.assertIsNotNone(orphan)
        self.assertEqual(orphan.auth_user_id, self.uni_admin_id)
        self.assertEqual(orphan.tenant_id, self.tenant.id)
        self.assertEqual(orphan.status, "FAILED")
        self.assertEqual(orphan.attempt_count, 1)
        self.assertIn("UpstreamAuthException", orphan.failure_reason)
        self.assertNotIn("secret_should_redact", orphan.failure_reason)

    def test_audit_persistence_failure_logs_structured_error_without_rollback(self) -> None:
        gateway = MagicMock()
        gateway.delete_user.side_effect = UpstreamAuthException("timeout")
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.super_token}")

        with (
            patch("interface.v1.views.build_use_cases") as mock_builder,
            patch(
                "infrastructure.persistence.repositories.DjangoAuthOrphanAuditRepository.record_orphan",
                side_effect=RuntimeError("db audit failure"),
            ),
            self.assertLogs("application.tenants.use_cases", level="ERROR") as cm,
        ):
            mock_builder.return_value = build_use_cases(auth_gateway=gateway)
            resp = self.client.delete(f"/api/v1/tenants/{self.tenant.id}")

        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        self.assertFalse(PublicTenant.objects.filter(id=self.tenant.id).exists())
        log_text = "\n".join(cm.output)
        self.assertIn(str(self.tenant.id), log_text)
        self.assertIn("UpstreamAuthException", log_text)
        self.assertIn("RuntimeError", log_text)

    def test_duplicate_orphan_failure_increments_existing_and_never_reopens_resolved(self) -> None:
        from infrastructure.persistence.repositories import DjangoAuthOrphanAuditRepository

        repo = DjangoAuthOrphanAuditRepository()
        now = datetime.now(UTC)
        uid = uuid.uuid4()

        first = repo.record_orphan(
            auth_user_id=uid,
            tenant_id=self.tenant.id,
            operation="TENANT_DELETE_AUTH_CLEANUP",
            failure_reason="UpstreamAuthException: 503",
            attempted_at=now,
        )
        second = repo.record_orphan(
            auth_user_id=uid,
            tenant_id=self.tenant.id,
            operation="TENANT_DELETE_AUTH_CLEANUP",
            failure_reason="UpstreamAuthException: 504",
            attempted_at=now,
        )
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(second["attempt_count"], 2)
        self.assertEqual(PublicAuthOrphanAuditLog.objects.count(), 1)

        repo.mark_resolved(orphan_id=uuid.UUID(first["id"]), resolved_at=now)
        third = repo.record_orphan(
            auth_user_id=uid,
            tenant_id=self.tenant.id,
            operation="TENANT_DELETE_AUTH_CLEANUP",
            failure_reason="UpstreamAuthException: late",
            attempted_at=now,
        )
        self.assertNotEqual(third["id"], first["id"])
        self.assertEqual(
            PublicAuthOrphanAuditLog.objects.get(id=first["id"]).status,
            "RESOLVED",
        )

    def test_super_admin_list_and_retry_flows_and_conflicts(self) -> None:
        orphan = PublicAuthOrphanAuditLog.objects.create(
            id=uuid.uuid4(),
            auth_user_id=self.uni_admin_id,
            tenant_id=self.tenant.id,
            operation="TENANT_DELETE_AUTH_CLEANUP",
            status="FAILED",
            failure_reason="UpstreamAuthException: initial",
            attempt_count=1,
        )

        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.super_token}")
        listed = self.client.get("/api/v1/platform/audit/auth-orphans")
        self.assertEqual(listed.status_code, status.HTTP_200_OK)
        self.assertEqual(listed.json()["count"], 1)
        self.assertEqual(listed.json()["results"][0]["auth_user_id"], str(self.uni_admin_id))

        # 1) Retry fails -> 502, status stays FAILED, attempt_count increments
        failing_gw = MagicMock()
        failing_gw.delete_user.side_effect = UpstreamAuthException("still down")
        with patch("interface.v1.views.build_use_cases") as mock_builder:
            mock_builder.return_value = build_use_cases(auth_gateway=failing_gw)
            failed_retry = self.client.post(
                f"/api/v1/platform/audit/auth-orphans/{orphan.id}/retry"
            )
        self.assertEqual(failed_retry.status_code, status.HTTP_502_BAD_GATEWAY)
        self.assertEqual(failed_retry.json()["status"], "FAILED")
        self.assertEqual(failed_retry.json()["attempt_count"], 2)

        # 2) Retry succeeds -> 200, status becomes RESOLVED
        ok_gw = MagicMock()
        with patch("interface.v1.views.build_use_cases") as mock_builder:
            mock_builder.return_value = build_use_cases(auth_gateway=ok_gw)
            ok_retry = self.client.post(
                f"/api/v1/platform/audit/auth-orphans/{orphan.id}/retry"
            )
        self.assertEqual(ok_retry.status_code, status.HTTP_200_OK)
        self.assertEqual(ok_retry.json()["status"], "RESOLVED")
        self.assertEqual(ok_retry.json()["attempt_count"], 3)
        self.assertIsNotNone(ok_retry.json()["resolved_at"])
        ok_gw.delete_user.assert_called_once_with(self.uni_admin_id)

        # 3) Retrying already-resolved record -> 409 ALREADY_RESOLVED
        conflict_gw = MagicMock()
        with patch("interface.v1.views.build_use_cases") as mock_builder:
            mock_builder.return_value = build_use_cases(auth_gateway=conflict_gw)
            dup_retry = self.client.post(
                f"/api/v1/platform/audit/auth-orphans/{orphan.id}/retry"
            )
        self.assertEqual(dup_retry.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(dup_retry.json()["code"], "ALREADY_RESOLVED")
        conflict_gw.delete_user.assert_not_called()

        # 4) Concurrent PENDING record -> 409 RETRY_IN_PROGRESS
        pending_orphan = PublicAuthOrphanAuditLog.objects.create(
            id=uuid.uuid4(),
            auth_user_id=self.student_id,
            tenant_id=self.tenant.id,
            operation="TENANT_DELETE_AUTH_CLEANUP",
            status="PENDING",
            failure_reason="in flight",
            attempt_count=1,
        )
        with patch("interface.v1.views.build_use_cases") as mock_builder:
            mock_builder.return_value = build_use_cases(auth_gateway=conflict_gw)
            pending_retry = self.client.post(
                f"/api/v1/platform/audit/auth-orphans/{pending_orphan.id}/retry"
            )
        self.assertEqual(pending_retry.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(pending_retry.json()["code"], "RETRY_IN_PROGRESS")

    def test_authorization_matrix_for_orphan_audit_and_retry(self) -> None:
        orphan = PublicAuthOrphanAuditLog.objects.create(
            id=uuid.uuid4(),
            auth_user_id=self.uni_admin_id,
            tenant_id=self.tenant.id,
            operation="TENANT_DELETE_AUTH_CLEANUP",
            status="FAILED",
            failure_reason="err",
            attempt_count=1,
        )
        self.client.credentials()
        self.assertEqual(
            self.client.get("/api/v1/platform/audit/auth-orphans").status_code,
            status.HTTP_401_UNAUTHORIZED,
        )
        self.assertEqual(
            self.client.post(f"/api/v1/platform/audit/auth-orphans/{orphan.id}/retry").status_code,
            status.HTTP_401_UNAUTHORIZED,
        )

        for token in (self.student_token, self.visitor_token, self.canteen_token, self.uni_token):
            self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
            self.assertEqual(
                self.client.get("/api/v1/platform/audit/auth-orphans").status_code,
                status.HTTP_403_FORBIDDEN,
            )
            self.assertEqual(
                self.client.post(
                    f"/api/v1/platform/audit/auth-orphans/{orphan.id}/retry"
                ).status_code,
                status.HTTP_403_FORBIDDEN,
            )
