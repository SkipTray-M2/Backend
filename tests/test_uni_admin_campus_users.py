"""Unit and API tests for UNI-04: UNI_ADMIN campus user provisioning (STUDENT, TEACHER, GUEST)."""

from __future__ import annotations

import ast
import pathlib
import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import jwt
from django.db import connection
from django.test import SimpleTestCase, override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from infrastructure.persistence.models import (
    PublicAdminProvisioningAuditLog,
    PublicCanteen,
    PublicProfile,
    PublicTenant,
    PublicTenantSettings,
)
from interface.v1.container import build_use_cases as real_build_use_cases
from interface.v1.tests import FakeSupabaseGateway, _build_ddl_statements

TEST_JWT_SECRET = "test-only-hs256-secret-32-bytes-minimum!"


class _TestAuthGateway(FakeSupabaseGateway):
    def __init__(self) -> None:
        super().__init__()
        self.updated_passwords: dict[str, str] = {}

    def update_user_password(self, *, user_id: uuid.UUID, new_password: str) -> None:
        self.updated_passwords[str(user_id)] = new_password


def _make_jwt(user_id: uuid.UUID, email: str) -> str:
    now = datetime.now(UTC)
    payload = {
        "sub": str(user_id),
        "email": email,
        "aud": "authenticated",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=30)).timestamp()),
    }
    return jwt.encode(payload, TEST_JWT_SECRET, algorithm="HS256")


class CampusUserArchitectureTests(SimpleTestCase):
    def test_clean_architecture_boundaries(self) -> None:
        base_dir = pathlib.Path(__file__).resolve().parent.parent
        checks = (
            (
                base_dir / "domain" / "accounts" / "policies.py",
                {"django", "rest_framework", "supabase", "application", "infrastructure", "interface"},
            ),
            (
                base_dir / "application" / "accounts" / "provision_campus_user.py",
                {"django", "rest_framework", "supabase", "infrastructure", "interface"},
            ),
        )
        for path, forbidden in checks:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            imported: set[str] = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imported.update(alias.name.split(".")[0] for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                    imported.add(node.module.split(".")[0])
            self.assertTrue(imported.isdisjoint(forbidden), f"{path}: {imported & forbidden}")


@override_settings(SUPABASE_JWT_SECRET=TEST_JWT_SECRET, SUPABASE_URL="", SECURE_SSL_REDIRECT=False)
class UniAdminCampusUserProvisioningTests(APITestCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        with connection.cursor() as cursor:
            for stmt in _build_ddl_statements(connection.vendor == "postgresql"):
                cursor.execute(stmt)

    def setUp(self) -> None:
        self.tenant = PublicTenant.objects.create(
            id=uuid.uuid4(),
            name="Skip University",
            slug="skip",
            is_active=True,
        )
        PublicTenantSettings.objects.create(
            id=uuid.uuid4(),
            tenant=self.tenant,
            display_name="Skip University",
            primary_color="#1B365D",
            timezone="Asia/Kolkata",
        )
        self.canteen = PublicCanteen.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            name="Main Canteen",
            code="MAIN",
            is_active=True,
        )
        self.uni_admin_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=self.uni_admin_id,
            name="Uni Admin",
            role="UNI_ADMIN",
            tenant_id=self.tenant.id,
            must_change_password=False,
        )
        self.uni_token = _make_jwt(self.uni_admin_id, "uniadmin@skip.com")
        self.auth_headers = {"HTTP_AUTHORIZATION": f"Bearer {self.uni_token}"}
        self.fake_gateway = _TestAuthGateway()

    def _build_patched_use_cases(self):
        return real_build_use_cases(auth_gateway=self.fake_gateway)

    def test_uni04_provision_student_teacher_and_time_bounded_guest(self) -> None:
        future_expiry = (datetime.now(UTC) + timedelta(days=3)).replace(microsecond=0)
        with patch(
            "interface.api.v1.uni_admin.account_views.build_use_cases",
            side_effect=self._build_patched_use_cases,
        ):
            # 1. Provision STUDENT
            student_resp = self.client.post(
                "/api/v1/uni-admin/users",
                data={
                    "full_name": "UNI04 Student",
                    "email": "uni04.student@skip.com",
                    "role": "STUDENT",
                    "canteen_id": None,
                },
                format="json",
                **self.auth_headers,
            )
            self.assertEqual(student_resp.status_code, status.HTTP_201_CREATED, student_resp.json())
            student_data = student_resp.json()
            self.assertEqual(student_data["role"], "STUDENT")
            self.assertEqual(student_data["full_name"], "UNI04 Student")
            self.assertEqual(student_data["email"], "uni04.student@skip.com")
            self.assertTrue(student_data["must_change_password"])
            self.assertIsNone(student_data["guest_expires_at"])
            self.assertTrue(len(student_data["temporary_password"]) >= 12)

            # 2. Provision TEACHER
            teacher_resp = self.client.post(
                "/api/v1/uni-admin/users",
                data={
                    "full_name": "UNI04 Teacher",
                    "email": "uni04.teacher@skip.com",
                    "role": "TEACHER",
                },
                format="json",
                **self.auth_headers,
            )
            self.assertEqual(teacher_resp.status_code, status.HTTP_201_CREATED, teacher_resp.json())
            teacher_data = teacher_resp.json()
            self.assertEqual(teacher_data["role"], "TEACHER")
            self.assertTrue(teacher_data["must_change_password"])
            self.assertTrue(len(teacher_data["temporary_password"]) >= 12)

            # 3. Provision time-bounded GUEST
            guest_resp = self.client.post(
                "/api/v1/uni-admin/users",
                data={
                    "full_name": "UNI04 Guest",
                    "email": "uni04.guest@skip.com",
                    "role": "GUEST",
                    "guest_expires_at": future_expiry.isoformat(),
                },
                format="json",
                **self.auth_headers,
            )
            self.assertEqual(guest_resp.status_code, status.HTTP_201_CREATED, guest_resp.json())
            guest_data = guest_resp.json()
            self.assertEqual(guest_data["role"], "GUEST")
            self.assertTrue(guest_data["must_change_password"])
            self.assertIsNotNone(guest_data["guest_expires_at"])
            self.assertTrue(len(guest_data["temporary_password"]) >= 12)

            # 4. List campus users & filter by role
            list_resp = self.client.get("/api/v1/uni-admin/users", **self.auth_headers)
            self.assertEqual(list_resp.status_code, status.HTTP_200_OK)
            self.assertEqual(list_resp.json()["count"], 4)  # uni_admin + 3 provisioned

            guest_list = self.client.get("/api/v1/uni-admin/users?role=GUEST", **self.auth_headers)
            self.assertEqual(guest_list.status_code, status.HTTP_200_OK)
            self.assertEqual(guest_list.json()["count"], 1)
            self.assertEqual(guest_list.json()["results"][0]["full_name"], "UNI04 Guest")

        # 5. Verify audit log entries
        actions = set(
            PublicAdminProvisioningAuditLog.objects.filter(tenant_id=self.tenant.id).values_list(
                "action", flat=True
            )
        )
        self.assertTrue({"STUDENT_PROVISIONED", "TEACHER_PROVISIONED", "GUEST_PROVISIONED"}.issubset(actions))

        # 6. Verify must_change_password enforcement & completion on first login
        student_token = _make_jwt(uuid.UUID(student_data["id"]), "uni04.student@skip.com")
        me_before = self.client.get(
            "/api/v1/accounts/me/",
            HTTP_AUTHORIZATION=f"Bearer {student_token}",
        )
        self.assertEqual(me_before.status_code, status.HTTP_200_OK)
        self.assertTrue(me_before.json()["must_change_password"])

        with patch(
            "interface.api.v1.uni_admin.account_views.build_use_cases",
            side_effect=self._build_patched_use_cases,
        ):
            setup_resp = self.client.post(
                "/api/v1/accounts/complete-password-setup/",
                data={"new_password": "NewStrongPassword!99"},
                format="json",
                HTTP_AUTHORIZATION=f"Bearer {student_token}",
            )
        self.assertEqual(setup_resp.status_code, status.HTTP_200_OK)

        me_after = self.client.get(
            "/api/v1/accounts/me/",
            HTTP_AUTHORIZATION=f"Bearer {student_token}",
        )
        self.assertEqual(me_after.status_code, status.HTTP_200_OK)
        self.assertFalse(me_after.json()["must_change_password"])

        # 7. Verify expired GUEST is rejected on authentication
        guest_id = uuid.UUID(guest_data["id"])
        guest_token = _make_jwt(guest_id, "uni04.guest@skip.com")
        active_guest_me = self.client.get(
            "/api/v1/accounts/me/",
            HTTP_AUTHORIZATION=f"Bearer {guest_token}",
        )
        self.assertEqual(active_guest_me.status_code, status.HTTP_200_OK)

        PublicProfile.objects.filter(id=guest_id).update(
            guest_expires_at=datetime.now(UTC) - timedelta(minutes=5)
        )
        expired_guest_me = self.client.get(
            "/api/v1/accounts/me/",
            HTTP_AUTHORIZATION=f"Bearer {guest_token}",
        )
        self.assertEqual(expired_guest_me.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_guest_validation_and_duplicate_email(self) -> None:
        with patch(
            "interface.api.v1.uni_admin.account_views.build_use_cases",
            side_effect=self._build_patched_use_cases,
        ):
            # Missing guest_expires_at
            no_expiry = self.client.post(
                "/api/v1/uni-admin/users",
                data={"full_name": "Guest No Exp", "email": "g1@skip.com", "role": "GUEST"},
                format="json",
                **self.auth_headers,
            )
            self.assertEqual(no_expiry.status_code, status.HTTP_400_BAD_REQUEST)
            self.assertEqual(no_expiry.json()["code"], "GUEST_EXPIRY_REQUIRED")

            # Past guest_expires_at
            past_expiry = self.client.post(
                "/api/v1/uni-admin/users",
                data={
                    "full_name": "Guest Past",
                    "email": "g2@skip.com",
                    "role": "GUEST",
                    "guest_expires_at": (datetime.now(UTC) - timedelta(hours=1)).isoformat(),
                },
                format="json",
                **self.auth_headers,
            )
            self.assertEqual(past_expiry.status_code, status.HTTP_400_BAD_REQUEST)
            self.assertEqual(past_expiry.json()["code"], "INVALID_GUEST_EXPIRY")

            # Duplicate email -> 409 EMAIL_EXISTS
            first = self.client.post(
                "/api/v1/uni-admin/users",
                data={"full_name": "Dup", "email": "dup@skip.com", "role": "TEACHER"},
                format="json",
                **self.auth_headers,
            )
            self.assertEqual(first.status_code, status.HTTP_201_CREATED)
            dup = self.client.post(
                "/api/v1/uni-admin/users",
                data={"full_name": "Dup 2", "email": "dup@skip.com", "role": "STUDENT"},
                format="json",
                **self.auth_headers,
            )
            self.assertEqual(dup.status_code, status.HTTP_409_CONFLICT)
            self.assertEqual(dup.json()["code"], "EMAIL_EXISTS")
