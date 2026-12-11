"""Unit and API tests for UNI_ADMIN bulk student CSV provisioning."""

from __future__ import annotations

import ast
import pathlib
import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import jwt
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import SimpleTestCase, override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from domain.accounts.policies import (
    build_student_provisioning_template_csv,
    parse_student_provisioning_csv,
    validate_student_csv_row,
)
from domain.common.exceptions import (
    EmailExistsException,
    UpstreamAuthException,
    ValidationDomainException,
)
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


class StudentProvisioningDomainAndArchitectureTests(SimpleTestCase):
    def test_clean_architecture_boundaries_for_new_modules(self) -> None:
        base_dir = pathlib.Path(__file__).resolve().parent.parent
        checks = (
            (
                base_dir / "domain" / "accounts" / "policies.py",
                {"django", "rest_framework", "supabase", "application", "infrastructure", "interface"},
            ),
            (
                base_dir / "application" / "accounts" / "provision_students_csv.py",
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

    def test_template_and_csv_parsing_rules(self) -> None:
        template = build_student_provisioning_template_csv()
        self.assertEqual(template, "name,email,roll_number,department,phone_number\n")

        # UTF-8 BOM, reordered columns, quoted comma, blank line skipped
        csv_text = (
            "\ufeffemail,Name,roll_number,department,phone_number\n"
            'alice@anna.edu,Alice,"CS001","Computer Science, AI",+91 98765 43210\n'
            ",,,,\n"
        )
        rows = parse_student_provisioning_csv(csv_text)
        self.assertEqual(len(rows), 1)
        validated = validate_student_csv_row(rows[0].raw_data)
        self.assertEqual(validated.name, "Alice")
        self.assertEqual(validated.email, "alice@anna.edu")
        self.assertEqual(validated.roll_number, "CS001")
        self.assertEqual(validated.department, "Computer Science, AI")
        self.assertEqual(validated.phone_number, "+91 98765 43210")

        # Invalid / empty CSV cases
        for bad_csv, expected_code in (
            ("", "EMPTY_CSV"),
            ("   \n\r\n", "EMPTY_CSV"),
            ("name,email,roll_number,department,phone_number\n", "EMPTY_CSV"),
            ("name,email,roll_number,department,phone_number\n,,,,\n", "EMPTY_CSV"),
            ("name,email,roll_number\nA,a@b.com,1\n", "INVALID_CSV_HEADERS"),
            ("name,email,email,department,phone_number\nA,a@b.com,b@b.com,CS,9876543210\n", "INVALID_CSV_HEADERS"),
            ("full_name,email,roll_number,department,phone_number\nA,a@b.com,1,CS,9876543210\n", "INVALID_CSV_HEADERS"),
            ("name,email,roll_number,department,phone_number,extra\nA,a@b.com,1,CS,9876543210,x\n", "INVALID_CSV_HEADERS"),
        ):
            with self.subTest(bad_csv=bad_csv):
                with self.assertRaises(ValidationDomainException) as ctx:
                    parse_student_provisioning_csv(bad_csv)
                self.assertEqual(ctx.exception.code, expected_code)

        # Row validation rules
        with self.assertRaises(ValidationDomainException) as phone_err:
            validate_student_csv_row(
                {
                    "name": "Bob",
                    "email": "bob@anna.edu",
                    "roll_number": "R1",
                    "department": "ECE",
                    "phone_number": "not-a-phone",
                }
            )
        self.assertEqual(phone_err.exception.code, "INVALID_PHONE_NUMBER")


@override_settings(SUPABASE_JWT_SECRET=TEST_JWT_SECRET, SUPABASE_URL="", SECURE_SSL_REDIRECT=False)
class UniAdminStudentProvisioningAPITests(APITestCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        with connection.cursor() as cursor:
            for stmt in _build_ddl_statements(connection.vendor == "postgresql"):
                cursor.execute(stmt)

    @classmethod
    def tearDownClass(cls) -> None:
        with connection.cursor() as cursor:
            if connection.vendor == "postgresql":
                cursor.execute("DROP TABLE IF EXISTS auth.users CASCADE")
            for table in (
                "admin_provisioning_audit_log",
                "canteens",
                "profiles",
                "tenant_settings",
                "tenants",
            ):
                cursor.execute(f"DROP TABLE IF EXISTS {table}")
        super().tearDownClass()

    def setUp(self) -> None:
        now = datetime.now(UTC)
        self.tenant = PublicTenant.objects.create(
            id=uuid.uuid4(),
            name="Anna University",
            slug="anna-univ",
            is_active=True,
            created_at=now,
            updated_at=now,
        )
        PublicTenantSettings.objects.create(
            id=uuid.uuid4(),
            tenant=self.tenant,
            display_name="Anna Univ Dining",
        )
        self.other_tenant = PublicTenant.objects.create(
            id=uuid.uuid4(),
            name="IIT Madras",
            slug="iitm",
            is_active=True,
            created_at=now,
            updated_at=now,
        )
        PublicTenantSettings.objects.create(
            id=uuid.uuid4(),
            tenant=self.other_tenant,
            display_name="IITM Dining",
        )

        self.canteen = PublicCanteen.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant.id,
            name="Main Canteen",
            is_active=True,
        )

        self.uni_admin_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=self.uni_admin_id,
            name="Anna Uni Admin",
            role="UNI_ADMIN",
            tenant_id=self.tenant.id,
            must_change_password=False,
        )
        self.uni_token = _make_jwt(self.uni_admin_id, "uniadmin@anna.edu")

        self.role_tokens: dict[str, str] = {}
        for role, canteen_id, tenant_id in (
            ("STUDENT", None, self.tenant.id),
            ("TEACHER", None, self.tenant.id),
            ("STAFF", self.canteen.id, self.tenant.id),
            ("CANTEEN_ADMIN", self.canteen.id, self.tenant.id),
            ("SUPER_ADMIN", None, None),
        ):
            uid = uuid.uuid4()
            PublicProfile.objects.create(
                id=uid,
                name=f"Test {role}",
                role=role,
                tenant_id=tenant_id,
                canteen_id=canteen_id,
                must_change_password=False,
            )
            self.role_tokens[role] = _make_jwt(uid, f"{role.lower()}@anna.edu")

    def tearDown(self) -> None:
        PublicAdminProvisioningAuditLog.objects.all().delete()
        PublicCanteen.objects.all().delete()
        PublicProfile.objects.all().delete()
        PublicTenantSettings.objects.all().delete()
        PublicTenant.objects.all().delete()

    def _auth(self, token: str, tenant_slug: str | None = None) -> dict[str, str]:
        headers = {"HTTP_AUTHORIZATION": f"Bearer {token}"}
        if tenant_slug is not None:
            headers["HTTP_X_TENANT_SLUG"] = tenant_slug
        return headers

    def _csv_file(self, content: bytes | str, filename: str = "students.csv") -> SimpleUploadedFile:
        raw = content.encode("utf-8") if isinstance(content, str) else content
        return SimpleUploadedFile(filename, raw, content_type="text/csv")

    def test_template_download_and_rbac(self) -> None:
        url = "/api/v1/uni-admin/students/provisioning/template/"

        # Unauthenticated -> 401
        unauth_resp = self.client.get(url)
        self.assertEqual(unauth_resp.status_code, status.HTTP_401_UNAUTHORIZED)

        # Non-UNI_ADMIN roles -> 403
        for role, token in self.role_tokens.items():
            with self.subTest(role=role):
                resp = self.client.get(url, **self._auth(token))
                self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

        # Pending password setup -> 403 PASSWORD_SETUP_REQUIRED
        PublicProfile.objects.filter(id=self.uni_admin_id).update(must_change_password=True)
        pending_resp = self.client.get(url, **self._auth(self.uni_token))
        self.assertEqual(pending_resp.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(pending_resp.data["code"], "PASSWORD_SETUP_REQUIRED")
        PublicProfile.objects.filter(id=self.uni_admin_id).update(must_change_password=False)

        # Cross-tenant header mismatch -> 403 (even with Accept: text/csv)
        cross_resp = self.client.get(
            url,
            HTTP_ACCEPT="text/csv",
            **self._auth(self.uni_token, tenant_slug="iitm"),
        )
        self.assertEqual(cross_resp.status_code, status.HTTP_403_FORBIDDEN)

        # Valid UNI_ADMIN request (without X-Tenant-Slug and with Accept: text/csv) -> 200 attachment
        ok_resp = self.client.get(url, HTTP_ACCEPT="text/csv", **self._auth(self.uni_token))
        self.assertEqual(ok_resp.status_code, status.HTTP_200_OK)
        self.assertTrue(ok_resp["Content-Type"].startswith("text/csv"))
        self.assertIn("attachment", ok_resp["Content-Disposition"])
        self.assertEqual(
            ok_resp.content.decode("utf-8").strip(),
            "name,email,roll_number,department,phone_number",
        )

    def test_import_rbac_and_bad_request_validation(self) -> None:
        url = "/api/v1/uni-admin/students/provisioning/import/"
        valid_csv = (
            "name,email,roll_number,department,phone_number\n"
            "Aarav,aarav@anna.edu,CS001,CSE,9876543210\n"
        )

        # Unauthenticated -> 401
        self.assertEqual(
            self.client.post(url, {"file": self._csv_file(valid_csv)}).status_code,
            status.HTTP_401_UNAUTHORIZED,
        )

        # Non-UNI_ADMIN -> 403
        for role, token in self.role_tokens.items():
            with self.subTest(role=role):
                resp = self.client.post(
                    url,
                    {"file": self._csv_file(valid_csv)},
                    **self._auth(token),
                )
                self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

        # Cross-tenant header mismatch -> 403
        cross_resp = self.client.post(
            url,
            {"file": self._csv_file(valid_csv)},
            **self._auth(self.uni_token, tenant_slug="iitm"),
        )
        self.assertEqual(cross_resp.status_code, status.HTTP_403_FORBIDDEN)

        cross_id_resp = self.client.post(
            url,
            {"file": self._csv_file(valid_csv)},
            HTTP_X_TENANT_ID=str(self.other_tenant.id),
            **self._auth(self.uni_token),
        )
        self.assertEqual(cross_id_resp.status_code, status.HTTP_403_FORBIDDEN)

        # Missing file -> 400
        missing_resp = self.client.post(url, {}, **self._auth(self.uni_token))
        self.assertEqual(missing_resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(missing_resp.data["code"], "MISSING_CSV_FILE")

        # Empty CSV / header-only CSV / invalid headers / invalid encoding -> 400
        bad_files = (
            (b"", "EMPTY_CSV"),
            ("name,email,roll_number,department,phone_number\n", "EMPTY_CSV"),
            ("name,email\nAarav,aarav@anna.edu\n", "INVALID_CSV_HEADERS"),
            ("bad,col,roll_number,department,phone_number\nA,a@b.com,1,CSE,9876543210\n", "INVALID_CSV_HEADERS"),
            (b"\xff\xfe\x00\x00", "INVALID_CSV_ENCODING"),
        )
        for raw, expected_code in bad_files:
            with self.subTest(expected_code=expected_code):
                resp = self.client.post(
                    url,
                    {"file": self._csv_file(raw)},
                    **self._auth(self.uni_token),
                )
                self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertEqual(resp.data["code"], expected_code)

    def test_import_full_success_tenant_scoping_and_duplicates_return_200(self) -> None:
        url = "/api/v1/uni-admin/students/provisioning/import/"

        # Existing student in OTHER tenant with roll_number "CS001" must NOT block Anna Univ
        PublicProfile.objects.create(
            id=uuid.uuid4(),
            name="IITM Student",
            id_number="CS001",
            role="STUDENT",
            tenant_id=self.other_tenant.id,
        )
        # Existing student in SAME tenant with roll_number "CS000" should cause skip
        PublicProfile.objects.create(
            id=uuid.uuid4(),
            name="Existing Anna Student",
            id_number="CS000",
            role="STUDENT",
            tenant_id=self.tenant.id,
        )

        fake_gateway = FakeSupabaseGateway(existing_emails={"already@anna.edu"})
        csv_body = (
            "\ufeffname,email,roll_number,department,phone_number\n"
            "Aarav Kumar,Aarav@Anna.edu,CS001,Computer Science,+919876543210\n"
            "Divya S,divya@anna.edu,,,\n"
            "Already In Auth,already@anna.edu,CS002,ECE,9876543211\n"
            "Dup In File,aarav@anna.edu,CS003,MECH,9876543212\n"
            "Existing Roll,newemail@anna.edu,cs000,CIVIL,9876543213\n"
        )

        with patch(
            "interface.api.v1.uni_admin.student_provisioning_views.v1_container.build_use_cases"
        ) as mock_build:
            mock_build.side_effect = lambda **kw: real_build_use_cases(auth_gateway=fake_gateway, **kw)
            resp = self.client.post(
                url,
                {"file": self._csv_file(csv_body), "tenant_id": str(self.other_tenant.id)},
                **self._auth(self.uni_token),
            )

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(
            resp.data,
            {
                "created_count": 2,
                "skipped_count": 3,
                "failed_count": 0,
                "errors": [],
            },
        )
        self.assertEqual(len(fake_gateway.created_users), 2)

        aarav = PublicProfile.objects.get(tenant_id=self.tenant.id, id_number="CS001")
        self.assertEqual(aarav.name, "Aarav Kumar")
        self.assertEqual(aarav.role, "STUDENT")
        self.assertEqual(aarav.department, "Computer Science")
        self.assertEqual(aarav.phone_number, "+919876543210")
        self.assertTrue(aarav.must_change_password)
        self.assertIsNone(aarav.canteen_id)

        divya = PublicProfile.objects.get(tenant_id=self.tenant.id, name="Divya S")
        self.assertIsNone(divya.id_number)
        self.assertIsNone(divya.department)
        self.assertIsNone(divya.phone_number)
        self.assertEqual(divya.role, "STUDENT")

        # Strict tenant scoping: zero new profiles created under other_tenant
        self.assertEqual(
            PublicProfile.objects.filter(tenant_id=self.other_tenant.id, role="STUDENT").count(),
            1,
        )
        self.assertEqual(
            PublicAdminProvisioningAuditLog.objects.filter(
                tenant_id=self.tenant.id,
                action="STUDENT_PROVISIONED",
                target_role="STUDENT",
            ).count(),
            2,
        )

    def test_import_partial_failures_and_auth_rollback_return_207(self) -> None:
        url = "/api/v1/uni-admin/students/provisioning/import/"
        fake_gateway = FakeSupabaseGateway(existing_emails={"dup@anna.edu"})

        class _PartialFailingGateway:
            def __init__(self) -> None:
                self.created: list[dict] = []
                self.deleted: list[uuid.UUID] = []

            def create_user(self, *, email: str, password: str, name: str) -> uuid.UUID:
                if email == "dup@anna.edu":
                    raise EmailExistsException(email)
                if email == "upstreamfail@anna.edu":
                    raise UpstreamAuthException("GoTrue timeout")
                uid = uuid.uuid4()
                self.created.append({"id": uid, "email": email, "name": name})
                return uid

            def delete_user(self, user_id: uuid.UUID) -> None:
                self.deleted.append(user_id)

            def revoke_sessions_for_users(self, user_ids: list[uuid.UUID]) -> None:
                pass

        gateway = _PartialFailingGateway()
        csv_body = (
            "name,email,roll_number,department,phone_number\n"
            "Good Student,good@anna.edu,CS101,CSE,9876543210\n"
            ",missingname@anna.edu,CS102,CSE,9876543211\n"
            "Bad Email,not-an-email,CS103,CSE,9876543212\n"
            "Bad Phone,badphone@anna.edu,CS104,CSE,abc\n"
            "Existing Auth,dup@anna.edu,CS105,CSE,9876543213\n"
            "Upstream Fail,upstreamfail@anna.edu,CS106,CSE,9876543214\n"
            "Extra Col,extra@anna.edu,CS107,CSE,9876543215,unexpected\n"
            "Rollback Row,rollback@anna.edu,CS108,CSE,9876543216\n"
            "After Rollback,after@anna.edu,CS109,ECE,9876543217\n"
        )

        orig_create = PublicProfile.objects.create

        def _failing_profile_create(*args, **kwargs):
            if kwargs.get("id_number") == "CS108":
                raise RuntimeError("Simulated DB error")
            return orig_create(*args, **kwargs)

        with (
            patch(
                "interface.api.v1.uni_admin.student_provisioning_views.v1_container.build_use_cases"
            ) as mock_build,
            patch.object(PublicProfile.objects, "create", side_effect=_failing_profile_create),
        ):
            mock_build.side_effect = lambda **kw: real_build_use_cases(auth_gateway=gateway, **kw)
            resp = self.client.post(
                url,
                {"file": self._csv_file(csv_body)},
                **self._auth(self.uni_token),
            )

        self.assertEqual(resp.status_code, 207)
        self.assertEqual(resp.data["created_count"], 2)
        self.assertEqual(resp.data["skipped_count"], 1)
        self.assertEqual(resp.data["failed_count"], 6)
        self.assertEqual(len(resp.data["errors"]), 6)
        self.assertEqual(
            [err["row"] for err in resp.data["errors"]],
            [3, 4, 5, 7, 8, 9],
        )
        # Auth user created for rollback@anna.edu was cleaned up via delete_user
        self.assertEqual(len(gateway.deleted), 1)
        self.assertTrue(PublicProfile.objects.filter(tenant_id=self.tenant.id, id_number="CS101").exists())
        self.assertTrue(PublicProfile.objects.filter(tenant_id=self.tenant.id, id_number="CS109").exists())
        self.assertFalse(PublicProfile.objects.filter(tenant_id=self.tenant.id, id_number="CS108").exists())
        # Keep unused fake_gateway reference clean
        self.assertEqual(len(fake_gateway.created_users), 0)
