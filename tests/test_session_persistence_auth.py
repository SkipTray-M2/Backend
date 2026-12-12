"""Automated tests for SupabaseJWTAuthentication, JWKS error handling, and /api/v1/accounts/me."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import jwt
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from django.db import connection
from django.test import override_settings
from jwt.algorithms import ECAlgorithm, RSAAlgorithm
from rest_framework import status
from rest_framework.test import APITestCase

from infrastructure.auth.authentication import _get_jwk_client
from infrastructure.persistence.models import (
    PublicCanteen,
    PublicProfile,
    PublicTenant,
    PublicTenantSettings,
)
from interface.v1.tests import TEST_JWT_SECRET, _build_ddl_statements, _make_supabase_jwt


def _make_custom_jwt(
    *,
    key,
    algorithm: str,
    user_id: uuid.UUID | str | None,
    email: str = "user@alpha.edu",
    delta_seconds: int = 3600,
    audience: str = "authenticated",
    issuer: str | None = None,
    headers: dict | None = None,
) -> str:
    now = datetime.now(UTC)
    payload: dict = {
        "email": email,
        "aud": audience,
        "role": "authenticated",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=delta_seconds)).timestamp()),
    }
    if user_id is not None:
        payload["sub"] = str(user_id)
    if issuer is not None:
        payload["iss"] = issuer
    return jwt.encode(payload, key, algorithm=algorithm, headers=headers)


@override_settings(
    SUPABASE_JWT_SECRET=TEST_JWT_SECRET,
    SUPABASE_URL="",
    SECURE_SSL_REDIRECT=False,
)
class SessionPersistenceAuthTests(APITestCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        is_pg = connection.vendor == "postgresql"
        with connection.cursor() as cursor:
            for ddl in _build_ddl_statements(is_pg):
                cursor.execute(ddl)

        cls.rsa_private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.rsa_jwk = json.loads(RSAAlgorithm.to_jwk(cls.rsa_private_key.public_key()))
        cls.rsa_jwk["kid"] = "rsa-key-1"
        cls.rsa_jwk["alg"] = "RS256"
        cls.rsa_jwk["use"] = "sig"

        cls.ec_private_key = ec.generate_private_key(ec.SECP256R1())
        cls.ec_jwk = json.loads(ECAlgorithm.to_jwk(cls.ec_private_key.public_key()))
        cls.ec_jwk["kid"] = "ec-key-1"
        cls.ec_jwk["alg"] = "ES256"
        cls.ec_jwk["use"] = "sig"

    def setUp(self) -> None:
        _get_jwk_client.cache_clear()
        PublicProfile.objects.all().delete()
        PublicCanteen.objects.all().delete()
        PublicTenantSettings.objects.all().delete()
        PublicTenant.objects.all().delete()

        self.tenant_a = PublicTenant.objects.create(
            id=uuid.uuid4(),
            name="Alpha University",
            slug="alpha-uni",
            is_active=True,
        )
        PublicTenantSettings.objects.create(
            id=uuid.uuid4(),
            tenant=self.tenant_a,
            display_name="Alpha Dining",
        )
        self.tenant_b = PublicTenant.objects.create(
            id=uuid.uuid4(),
            name="Beta University",
            slug="beta-uni",
            is_active=True,
        )
        PublicTenantSettings.objects.create(
            id=uuid.uuid4(),
            tenant=self.tenant_b,
            display_name="Beta Dining",
        )
        self.suspended_tenant = PublicTenant.objects.create(
            id=uuid.uuid4(),
            name="Suspended University",
            slug="suspended-uni",
            is_active=False,
        )
        PublicTenantSettings.objects.create(
            id=uuid.uuid4(),
            tenant=self.suspended_tenant,
            display_name="Suspended Dining",
        )

        self.canteen_a = PublicCanteen.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_a.id,
            name="Alpha Main Canteen",
            is_active=True,
        )

        self.super_admin_id = uuid.uuid4()
        self.uni_admin_id = uuid.uuid4()
        self.canteen_admin_id = uuid.uuid4()
        self.staff_id = uuid.uuid4()
        self.suspended_user_id = uuid.uuid4()
        self.suspended_tenant_user_id = uuid.uuid4()
        self.unbound_user_id = uuid.uuid4()

        PublicProfile.objects.create(
            id=self.super_admin_id,
            name="Super Admin",
            role="SUPER_ADMIN",
            tenant_id=None,
            must_change_password=False,
        )
        PublicProfile.objects.create(
            id=self.uni_admin_id,
            name="Uni Admin A",
            role="UNI_ADMIN",
            tenant_id=self.tenant_a.id,
            must_change_password=False,
        )
        PublicProfile.objects.create(
            id=self.canteen_admin_id,
            name="Canteen Admin A",
            role="CANTEEN_ADMIN",
            tenant_id=self.tenant_a.id,
            canteen_id=self.canteen_a.id,
            must_change_password=False,
        )
        PublicProfile.objects.create(
            id=self.staff_id,
            name="Staff A",
            role="STAFF",
            tenant_id=self.tenant_a.id,
            canteen_id=self.canteen_a.id,
            must_change_password=False,
        )
        PublicProfile.objects.create(
            id=self.suspended_user_id,
            name="Suspended Staff",
            role="STAFF",
            tenant_id=self.tenant_a.id,
            canteen_id=self.canteen_a.id,
            suspended_until=datetime.now(UTC) + timedelta(days=1),
            must_change_password=False,
        )
        PublicProfile.objects.create(
            id=self.suspended_tenant_user_id,
            name="Suspended Tenant Admin",
            role="UNI_ADMIN",
            tenant_id=self.suspended_tenant.id,
            must_change_password=False,
        )
        PublicProfile.objects.create(
            id=self.unbound_user_id,
            name="Unbound Student",
            role="STUDENT",
            tenant_id=None,
            must_change_password=False,
        )

    def tearDown(self) -> None:
        _get_jwk_client.cache_clear()
        super().tearDown()

    def test_valid_hs256_jwt_authenticates_and_returns_me(self) -> None:
        token = _make_supabase_jwt(self.uni_admin_id, "unia@alpha.edu")
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

        resp = self.client.get("/api/v1/accounts/me")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        body = resp.json()
        self.assertEqual(body["id"], str(self.uni_admin_id))
        self.assertEqual(body["email"], "unia@alpha.edu")
        self.assertEqual(body["role"], "UNI_ADMIN")
        self.assertEqual(body["tenant_id"], str(self.tenant_a.id))
        self.assertEqual(body["tenant_slug"], "alpha-uni")
        self.assertEqual(body["tenant"]["id"], str(self.tenant_a.id))

    @override_settings(SUPABASE_URL="https://proj.supabase.co")
    def test_valid_rs256_and_es256_jwts_with_mocked_jwks(self) -> None:
        jwks_payload = {"keys": [self.rsa_jwk, self.ec_jwk]}

        with patch("jwt.PyJWKClient.fetch_data", return_value=jwks_payload):
            rs_token = _make_custom_jwt(
                key=self.rsa_private_key,
                algorithm="RS256",
                user_id=self.uni_admin_id,
                email="unia@alpha.edu",
                issuer="https://proj.supabase.co/auth/v1",
                headers={"kid": "rsa-key-1"},
            )
            self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {rs_token}")
            rs_resp = self.client.get("/api/v1/accounts/me")
            self.assertEqual(rs_resp.status_code, status.HTTP_200_OK)
            self.assertEqual(rs_resp.json()["id"], str(self.uni_admin_id))

            es_token = _make_custom_jwt(
                key=self.ec_private_key,
                algorithm="ES256",
                user_id=self.canteen_admin_id,
                email="cana@alpha.edu",
                issuer="https://proj.supabase.co/auth/v1",
                headers={"kid": "ec-key-1"},
            )
            self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {es_token}")
            es_resp = self.client.get("/api/v1/accounts/me")
            self.assertEqual(es_resp.status_code, status.HTTP_200_OK)
            self.assertEqual(es_resp.json()["role"], "CANTEEN_ADMIN")
            self.assertEqual(es_resp.json()["canteen_id"], str(self.canteen_a.id))

    def test_invalid_signature_returns_401(self) -> None:
        bad_sig_token = _make_custom_jwt(
            key="wrong-secret-0123456789abcdef0123456789",
            algorithm="HS256",
            user_id=self.uni_admin_id,
        )
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {bad_sig_token}")
        resp = self.client.get("/api/v1/accounts/me")
        self.assertEqual(resp.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(resp.json()["code"], "UNAUTHORIZED")

    def test_expired_jwt_returns_401_and_within_leeway_returns_200(self) -> None:
        expired_token = _make_custom_jwt(
            key=TEST_JWT_SECRET,
            algorithm="HS256",
            user_id=self.uni_admin_id,
            delta_seconds=-120,
        )
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {expired_token}")
        expired_resp = self.client.get("/api/v1/accounts/me")
        self.assertEqual(expired_resp.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(expired_resp.json()["code"], "UNAUTHORIZED")

        leeway_token = _make_custom_jwt(
            key=TEST_JWT_SECRET,
            algorithm="HS256",
            user_id=self.uni_admin_id,
            delta_seconds=-30,
        )
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {leeway_token}")
        leeway_resp = self.client.get("/api/v1/accounts/me")
        self.assertEqual(leeway_resp.status_code, status.HTTP_200_OK)

    def test_newly_refreshed_access_token_after_expiry_returns_200(self) -> None:
        """Verifies acceptance of a newly issued access JWT after an expired token (does not exercise Supabase refresh-token rotation)."""
        expired_token = _make_custom_jwt(
            key=TEST_JWT_SECRET,
            algorithm="HS256",
            user_id=self.staff_id,
            email="staff@alpha.edu",
            delta_seconds=-180,
        )
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {expired_token}")
        first_resp = self.client.get("/api/v1/accounts/me")
        self.assertEqual(first_resp.status_code, status.HTTP_401_UNAUTHORIZED)

        refreshed_token = _make_custom_jwt(
            key=TEST_JWT_SECRET,
            algorithm="HS256",
            user_id=self.staff_id,
            email="staff@alpha.edu",
            delta_seconds=3600,
        )
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {refreshed_token}")
        second_resp = self.client.get("/api/v1/accounts/me")
        self.assertEqual(second_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(second_resp.json()["id"], str(self.staff_id))
        self.assertEqual(second_resp.json()["role"], "STAFF")
        self.assertEqual(second_resp.json()["canteen_id"], str(self.canteen_a.id))
        self.assertEqual(second_resp.json()["tenant_slug"], "alpha-uni")

    def test_malformed_header_malformed_jwt_and_unsupported_alg_return_401(self) -> None:
        self.client.credentials(HTTP_AUTHORIZATION="Token abc.def.ghi")
        self.assertEqual(self.client.get("/api/v1/accounts/me").status_code, status.HTTP_401_UNAUTHORIZED)

        self.client.credentials(HTTP_AUTHORIZATION="Bearer not-a-jwt")
        self.assertEqual(self.client.get("/api/v1/accounts/me").status_code, status.HTTP_401_UNAUTHORIZED)

        unsupported_alg_token = _make_custom_jwt(
            key=TEST_JWT_SECRET,
            algorithm="HS512",
            user_id=self.uni_admin_id,
        )
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {unsupported_alg_token}")
        resp = self.client.get("/api/v1/accounts/me")
        self.assertEqual(resp.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(resp.json()["code"], "UNAUTHORIZED")

    def test_missing_or_invalid_subject_returns_401(self) -> None:
        missing_sub_token = _make_custom_jwt(
            key=TEST_JWT_SECRET,
            algorithm="HS256",
            user_id=None,
        )
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {missing_sub_token}")
        self.assertEqual(self.client.get("/api/v1/accounts/me").status_code, status.HTTP_401_UNAUTHORIZED)

        bad_sub_token = _make_custom_jwt(
            key=TEST_JWT_SECRET,
            algorithm="HS256",
            user_id="not-a-uuid",
        )
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {bad_sub_token}")
        self.assertEqual(self.client.get("/api/v1/accounts/me").status_code, status.HTTP_401_UNAUTHORIZED)

    @override_settings(SUPABASE_URL="https://proj.supabase.co")
    def test_unknown_jwks_kid_returns_401_without_leaking_details(self) -> None:
        jwks_payload = {"keys": [self.rsa_jwk]}
        unknown_kid_token = _make_custom_jwt(
            key=self.rsa_private_key,
            algorithm="RS256",
            user_id=self.uni_admin_id,
            issuer="https://proj.supabase.co/auth/v1",
            headers={"kid": "unknown-kid-999"},
        )

        with patch("jwt.PyJWKClient.fetch_data", return_value=jwks_payload):
            self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {unknown_kid_token}")
            resp = self.client.get("/api/v1/accounts/me")

        self.assertEqual(resp.status_code, status.HTTP_401_UNAUTHORIZED)
        body = resp.json()
        self.assertEqual(body["code"], "UNAUTHORIZED")
        self.assertNotIn("unknown-kid-999", body["error"])

    @override_settings(SUPABASE_URL="https://proj.supabase.co")
    def test_jwks_network_failure_returns_502_without_leaking_details(self) -> None:
        rs_token = _make_custom_jwt(
            key=self.rsa_private_key,
            algorithm="RS256",
            user_id=self.uni_admin_id,
            issuer="https://proj.supabase.co/auth/v1",
            headers={"kid": "rsa-key-1"},
        )
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {rs_token}")

        with patch(
            "jwt.PyJWKClient.fetch_data",
            side_effect=jwt.PyJWKClientConnectionError("timed out connecting to https://proj.supabase.co"),
        ):
            resp = self.client.get("/api/v1/accounts/me")

        self.assertEqual(resp.status_code, status.HTTP_502_BAD_GATEWAY)
        body = resp.json()
        self.assertEqual(body["code"], "SUPABASE_AUTH_ERROR")
        self.assertNotIn("proj.supabase.co", body["error"])
        self.assertNotIn("timed out", body["error"])

    @override_settings(SUPABASE_URL="https://proj.supabase.co")
    def test_malformed_jwks_json_returns_502_without_leaking_details(self) -> None:
        rs_token = _make_custom_jwt(
            key=self.rsa_private_key,
            algorithm="RS256",
            user_id=self.uni_admin_id,
            issuer="https://proj.supabase.co/auth/v1",
            headers={"kid": "rsa-key-1"},
        )
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {rs_token}")

        with patch(
            "jwt.PyJWKClient.fetch_data",
            side_effect=json.JSONDecodeError("Expecting value", "<html>502</html>", 0),
        ):
            resp = self.client.get("/api/v1/accounts/me")

        self.assertEqual(resp.status_code, status.HTTP_502_BAD_GATEWAY)
        body = resp.json()
        self.assertEqual(body["code"], "SUPABASE_AUTH_ERROR")
        self.assertNotIn("<html>", body["error"])

    def test_missing_profile_suspended_user_and_suspended_tenant(self) -> None:
        missing_profile_token = _make_supabase_jwt(uuid.uuid4(), "ghost@alpha.edu")
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {missing_profile_token}")
        self.assertEqual(self.client.get("/api/v1/accounts/me").status_code, status.HTTP_401_UNAUTHORIZED)

        suspended_user_token = _make_supabase_jwt(self.suspended_user_id, "suspended@alpha.edu")
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {suspended_user_token}")
        self.assertEqual(self.client.get("/api/v1/accounts/me").status_code, status.HTTP_401_UNAUTHORIZED)

        suspended_tenant_token = _make_supabase_jwt(self.suspended_tenant_user_id, "admin@suspended.edu")
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {suspended_tenant_token}")
        tenant_resp = self.client.get("/api/v1/accounts/me")
        self.assertEqual(tenant_resp.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(tenant_resp.json()["code"], "TENANT_SUSPENDED")

    def test_accounts_me_ignores_forged_tenant_slug_and_preserves_super_admin_and_unbound_isolation(self) -> None:
        # Canteen Admin ignores forged X-Tenant-Slug and receives profile-bound tenant_a
        canteen_token = _make_supabase_jwt(self.canteen_admin_id, "cana@alpha.edu")
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {canteen_token}")
        me_canteen = self.client.get("/api/v1/accounts/me", HTTP_X_TENANT_SLUG="beta-uni")
        self.assertEqual(me_canteen.status_code, status.HTTP_200_OK)
        self.assertEqual(me_canteen.json()["tenant_slug"], "alpha-uni")
        self.assertEqual(me_canteen.json()["tenant"]["id"], str(self.tenant_a.id))
        self.assertEqual(me_canteen.json()["canteen_id"], str(self.canteen_a.id))

        # SUPER_ADMIN ignores X-Tenant-Slug and returns tenant_slug=None
        super_token = _make_supabase_jwt(self.super_admin_id, "super@skiptray.in")
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {super_token}")
        me_super = self.client.get("/api/v1/accounts/me", HTTP_X_TENANT_SLUG="beta-uni")
        self.assertEqual(me_super.status_code, status.HTTP_200_OK)
        self.assertEqual(me_super.json()["role"], "SUPER_ADMIN")
        self.assertIsNone(me_super.json()["tenant_slug"])

        # Non-SUPER_ADMIN with tenant_id=None is rejected with 403
        unbound_token = _make_supabase_jwt(self.unbound_user_id, "unbound@alpha.edu")
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {unbound_token}")
        me_unbound = self.client.get("/api/v1/accounts/me")
        self.assertEqual(me_unbound.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(me_unbound.json()["code"], "FORBIDDEN")
