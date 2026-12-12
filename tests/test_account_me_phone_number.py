"""Unit and API tests for user phone_number support on GET/PATCH /api/v1/accounts/me."""

from __future__ import annotations

import ast
import pathlib
import uuid
from datetime import UTC, datetime, timedelta

import jwt
from django.db import connection
from django.test import SimpleTestCase, override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from domain.accounts.policies import validate_and_normalize_phone_number
from domain.common.exceptions import ValidationDomainException
from infrastructure.persistence.models import (
    PublicProfile,
    PublicTenant,
    PublicTenantSettings,
)
from interface.v1.tests import TEST_JWT_SECRET, _build_ddl_statements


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


class AccountPhoneNumberDomainTests(SimpleTestCase):
    def test_clean_architecture_boundaries(self) -> None:
        base_dir = pathlib.Path(__file__).resolve().parent.parent
        checks = (
            (
                base_dir / "domain" / "accounts" / "policies.py",
                {
                    "django",
                    "rest_framework",
                    "supabase",
                    "application",
                    "infrastructure",
                    "interface",
                },
            ),
            (
                base_dir / "application" / "accounts" / "update_phone_number.py",
                {"django", "rest_framework", "supabase", "infrastructure", "interface"},
            ),
        )
        for path, forbidden in checks:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            imported: set[str] = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imported.update(alias.name.split(".")[0] for alias in node.names)
                elif (
                    isinstance(node, ast.ImportFrom) and node.module and node.level == 0
                ):
                    imported.add(node.module.split(".")[0])
            self.assertTrue(
                imported.isdisjoint(forbidden), f"{path}: {imported & forbidden}"
            )

    def test_valid_e164_and_indian_mobile_numbers(self) -> None:
        self.assertIsNone(validate_and_normalize_phone_number(None))
        self.assertEqual(
            validate_and_normalize_phone_number("9876543210"), "+919876543210"
        )
        self.assertEqual(
            validate_and_normalize_phone_number("6000000000"), "+916000000000"
        )
        self.assertEqual(
            validate_and_normalize_phone_number("98765 43210"), "+919876543210"
        )
        self.assertEqual(
            validate_and_normalize_phone_number("98765-43210"), "+919876543210"
        )
        self.assertEqual(
            validate_and_normalize_phone_number("+919876543210"), "+919876543210"
        )
        self.assertEqual(
            validate_and_normalize_phone_number("+91 98765 43210"), "+919876543210"
        )
        self.assertEqual(
            validate_and_normalize_phone_number("+14155552671"), "+14155552671"
        )
        self.assertEqual(
            validate_and_normalize_phone_number("+44 20 7946 0958"), "+442079460958"
        )

    def test_malformed_phone_numbers_raise_invalid_phone_number(self) -> None:
        invalid_inputs = (
            "",
            "   ",
            9876543210,
            True,
            ["+919876543210"],
            {"phone": "+919876543210"},
            "5876543210",
            "0987654321",
            "+915876543210",
            "+91987654321",
            "+9198765432100",
            "+0123456789",
            "+12345",
            "+1234567890123456",
            "not-a-phone",
            "+91-abc-1234",
        )
        for bad in invalid_inputs:
            with self.subTest(bad=bad):
                with self.assertRaises(ValidationDomainException) as ctx:
                    validate_and_normalize_phone_number(bad)
                self.assertEqual(ctx.exception.code, "INVALID_PHONE_NUMBER")


@override_settings(
    SUPABASE_JWT_SECRET=TEST_JWT_SECRET,
    SUPABASE_URL="",
    SECURE_SSL_REDIRECT=False,
)
class AccountMePhoneNumberAPITests(APITestCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        with connection.cursor() as cursor:
            for stmt in _build_ddl_statements(connection.vendor == "postgresql"):
                cursor.execute(stmt)

    @classmethod
    def tearDownClass(cls) -> None:
        is_pg = connection.vendor == "postgresql"
        cascade = " CASCADE" if is_pg else ""
        with connection.cursor() as cursor:
            for table in ("profiles", "tenant_settings", "tenants"):
                cursor.execute(f"DROP TABLE IF EXISTS {table}{cascade}")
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

        self.student_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=self.student_id,
            name="Aarav Student",
            role="STUDENT",
            tenant_id=self.tenant.id,
            phone_number=None,
            must_change_password=False,
        )
        self.student_token = _make_jwt(self.student_id, "aarav@anna.edu")

        self.super_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=self.super_id,
            name="Root Super Admin",
            role="SUPER_ADMIN",
            tenant_id=None,
            phone_number="+919811112222",
            must_change_password=False,
        )
        self.super_token = _make_jwt(self.super_id, "super@skiptray.com")

    def tearDown(self) -> None:
        PublicProfile.objects.all().delete()
        PublicTenantSettings.objects.all().delete()
        PublicTenant.objects.all().delete()

    def _auth(self, token: str) -> dict[str, str]:
        return {"HTTP_AUTHORIZATION": f"Bearer {token}"}

    def test_get_and_patch_accounts_me_phone_number_lifecycle(self) -> None:
        # Unauthenticated rejected
        self.assertEqual(
            self.client.get("/api/v1/accounts/me").status_code,
            status.HTTP_401_UNAUTHORIZED,
        )
        self.assertEqual(
            self.client.patch(
                "/api/v1/accounts/me", {"phone_number": "9876543210"}, format="json"
            ).status_code,
            status.HTTP_401_UNAUTHORIZED,
        )

        # GET initially exposes phone_number: null
        get_initial = self.client.get(
            "/api/v1/accounts/me", **self._auth(self.student_token)
        )
        self.assertEqual(get_initial.status_code, status.HTTP_200_OK)
        self.assertIn("phone_number", get_initial.data)
        self.assertIsNone(get_initial.data["phone_number"])

        # PATCH with 10-digit Indian mobile normalizes to E.164 and persists
        patch_indian = self.client.patch(
            "/api/v1/accounts/me",
            {"phone_number": "9876543210"},
            format="json",
            **self._auth(self.student_token),
        )
        self.assertEqual(patch_indian.status_code, status.HTTP_200_OK)
        self.assertEqual(patch_indian.data["phone_number"], "+919876543210")
        self.assertEqual(patch_indian.data["tenant_slug"], "anna-univ")
        self.assertEqual(
            PublicProfile.objects.get(id=self.student_id).phone_number, "+919876543210"
        )

        # Subsequent GET reflects persisted phone_number
        get_after = self.client.get(
            "/api/v1/accounts/me", **self._auth(self.student_token)
        )
        self.assertEqual(get_after.status_code, status.HTTP_200_OK)
        self.assertEqual(get_after.data["phone_number"], "+919876543210")

        # PATCH with international E.164
        patch_e164 = self.client.patch(
            "/api/v1/accounts/me",
            {"phone_number": "+14155552671"},
            format="json",
            **self._auth(self.student_token),
        )
        self.assertEqual(patch_e164.status_code, status.HTTP_200_OK)
        self.assertEqual(patch_e164.data["phone_number"], "+14155552671")

        # Malformed payloads return 400 INVALID_PHONE_NUMBER and leave DB unchanged
        for bad_payload in (
            {},
            {"phone_number": ""},
            {"phone_number": "   "},
            {"phone_number": "5876543210"},
            {"phone_number": "+915876543210"},
            {"phone_number": "12345"},
            {"phone_number": "not-a-phone"},
            {"phone_number": 9876543210},
        ):
            with self.subTest(bad_payload=bad_payload):
                bad_resp = self.client.patch(
                    "/api/v1/accounts/me",
                    bad_payload,
                    format="json",
                    **self._auth(self.student_token),
                )
                self.assertEqual(bad_resp.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertEqual(bad_resp.data["code"], "INVALID_PHONE_NUMBER")
                self.assertEqual(
                    PublicProfile.objects.get(id=self.student_id).phone_number,
                    "+14155552671",
                )

        # PATCH with null clears phone_number
        patch_clear = self.client.patch(
            "/api/v1/accounts/me",
            {"phone_number": None},
            format="json",
            **self._auth(self.student_token),
        )
        self.assertEqual(patch_clear.status_code, status.HTTP_200_OK)
        self.assertIsNone(patch_clear.data["phone_number"])
        self.assertIsNone(PublicProfile.objects.get(id=self.student_id).phone_number)

        # SUPER_ADMIN without tenant_id also exposes and updates phone_number
        super_get = self.client.get(
            "/api/v1/accounts/me", **self._auth(self.super_token)
        )
        self.assertEqual(super_get.status_code, status.HTTP_200_OK)
        self.assertEqual(super_get.data["phone_number"], "+919811112222")
        self.assertIsNone(super_get.data["tenant_slug"])

        super_patch = self.client.patch(
            "/api/v1/accounts/me",
            {"phone_number": "9123456789"},
            format="json",
            **self._auth(self.super_token),
        )
        self.assertEqual(super_patch.status_code, status.HTTP_200_OK)
        self.assertEqual(super_patch.data["phone_number"], "+919123456789")
