"""Tests for OPS-01 Cloud Run readiness and 6B-05/OPS-01 payment rate limiting."""

from __future__ import annotations

import hashlib
import hmac
import importlib
import json
import os
import subprocess
import sys
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

import jwt
from django.core.cache import cache
from django.core.cache.backends.locmem import LocMemCache
from django.core.exceptions import ImproperlyConfigured
from django.db import connection
from django.test import RequestFactory, SimpleTestCase, override_settings
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.test import APITestCase

from application.payments.ports import GatewaySessionResult, GatewayStatusResult
from config.startup_validation import validate_startup_configuration
from domain.canteens.scheduling import IST
from infrastructure.payments.repositories import PaymentIntentModel
from infrastructure.persistence.models import (
    PublicCanteen,
    PublicCanteenTaxConfig,
    PublicInvProduct,
    PublicLunchSlotConfig,
    PublicMenuItem,
    PublicProfile,
    PublicTenant,
    PublicTenantSettings,
)
from interface.v1.payments.throttles import (
    PaymentIntentIPThrottle,
    get_trusted_client_ip,
)
from interface.v1.payments.views import PaymentIntentCreateView
from interface.v1.payments.views import (
    build_payment_use_cases as real_build_payment_use_cases,
)
from interface.v1.tests import TEST_JWT_SECRET, _build_ddl_statements

BASE_DIR = Path(__file__).resolve().parent.parent


def _valid_prod_env(**overrides: str) -> dict[str, str]:
    env = {
        "DEBUG": "False",
        "SECRET_KEY": "prod_secret_sentinel_value_do_not_leak",
        "DATABASE_URL": "postgresql://postgres:ci-only-db-pass@localhost:6543/postgres",
        "DB_CONN_MAX_AGE": "0",
        "ALLOWED_HOSTS": "api.skiptray.com,.run.app",
        "SUPABASE_URL": "https://project.supabase.co",
        "SUPABASE_SERVICE_ROLE_KEY": "supabase_service_role_sentinel",
        "SUPABASE_JWT_SECRET": "supabase_jwt_secret_sentinel",
        "ZOHO_PAY_CLIENT_ID": "zoho_client_id_sentinel",
        "ZOHO_PAY_CLIENT_SECRET": "zoho_client_secret_sentinel",
        "ZOHO_PAY_REFRESH_TOKEN": "zoho_refresh_token_sentinel",
        "ZOHO_PAY_ACCOUNT_ID": "zoho_account_id_sentinel",
        "ZOHO_PAY_WEBHOOK_SECRET": "zoho_webhook_secret_sentinel",
        "ZOHO_PAY_BASE_URL": "https://payments.zoho.in/api/v1",
    }
    env.update(overrides)
    return env


def _build_local_payment_ddl(is_postgres: bool) -> list[str]:
    uuid_type = "UUID" if is_postgres else "TEXT"
    dt_type = "TIMESTAMPTZ" if is_postgres else "TEXT"
    json_type = "JSONB" if is_postgres else "TEXT"
    json_default = "'{}'::jsonb" if is_postgres else "'{}'"
    gst_type = "NUMERIC(5,2)" if is_postgres else "REAL"
    return [
        f"""
        CREATE TABLE IF NOT EXISTS payment_intents (
            id {uuid_type} PRIMARY KEY,
            tenant_id {uuid_type} NOT NULL,
            canteen_id {uuid_type} NOT NULL,
            user_id {uuid_type} NOT NULL,
            idempotency_key VARCHAR(128) NOT NULL,
            request_hash VARCHAR(128) NOT NULL,
            cart_snapshot {json_type} NOT NULL DEFAULT {json_default},
            pickup_slot {dt_type} NOT NULL,
            subtotal_paise INTEGER NOT NULL DEFAULT 0,
            gst_rate_percent {gst_type} NOT NULL DEFAULT 0.00,
            gst_amount_paise INTEGER NOT NULL DEFAULT 0,
            amount_paise INTEGER NOT NULL,
            is_tax_inclusive BOOLEAN NOT NULL DEFAULT TRUE,
            currency VARCHAR(8) NOT NULL DEFAULT 'INR',
            provider VARCHAR(24) NOT NULL,
            provider_order_id VARCHAR(128) NOT NULL UNIQUE,
            payment_session_id VARCHAR(255) NOT NULL DEFAULT '',
            upi_uri TEXT NOT NULL DEFAULT '',
            payment_url TEXT NOT NULL DEFAULT '',
            status VARCHAR(32) NOT NULL DEFAULT 'CREATED',
            order_id {uuid_type} NULL,
            expires_at {dt_type} NOT NULL,
            created_at {dt_type} NOT NULL,
            UNIQUE (user_id, idempotency_key)
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS payment_webhook_events (
            id {uuid_type} PRIMARY KEY,
            provider VARCHAR(32) NOT NULL,
            provider_event_id VARCHAR(255) NOT NULL,
            provider_order_id VARCHAR(128) NOT NULL DEFAULT '',
            event_type VARCHAR(128) NOT NULL,
            raw_payload {json_type} NOT NULL DEFAULT {json_default},
            signature_valid BOOLEAN NOT NULL DEFAULT FALSE,
            processed_at {dt_type} NULL,
            UNIQUE (provider, provider_event_id)
        )
        """,
    ]


def _make_jwt(user_id: uuid.UUID, email: str = "student@uni.edu") -> str:
    now = datetime.now(UTC)
    payload = {
        "sub": str(user_id),
        "email": email,
        "aud": "authenticated",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(hours=1)).timestamp()),
    }
    return jwt.encode(payload, TEST_JWT_SECRET, algorithm="HS256")


class _MockGateway:
    def __init__(self) -> None:
        self.create_calls: list[dict] = []

    def create_session(
        self,
        *,
        provider_order_id: str,
        amount_paise: int,
        currency: str,
        customer_id: str,
        customer_phone: str,
    ) -> GatewaySessionResult:
        self.create_calls.append({"provider_order_id": provider_order_id})
        return GatewaySessionResult(
            provider_order_id=provider_order_id,
            payment_session_id=f"sess_{provider_order_id}",
            upi_uri=f"upi://pay?pa=skiptray@upi&tr={provider_order_id}",
            payment_url=f"https://pay.example.test/{provider_order_id}",
        )

    def fetch_status(self, *, provider_order_id: str) -> GatewayStatusResult:
        return GatewayStatusResult(
            provider_order_id=provider_order_id,
            raw_status="ACTIVE",
            is_paid=False,
            paid_amount_paise=None,
            currency="INR",
        )

    def initiate_refund(
        self,
        *,
        provider_order_id: str,
        refund_id: str,
        amount_paise: int,
        reason: str,
    ) -> str:
        return f"rfnd_{refund_id}"


class CloudRunReadinessTests(SimpleTestCase):
    """OPS-01 tests for /healthz, startup validation, pooler config, and Cloud Run startup."""

    @override_settings(
        ALLOWED_HOSTS=["testserver", "localhost", "127.0.0.1"],
        SECURE_SSL_REDIRECT=False,
    )
    def test_healthz_endpoint_unauthenticated_fast_and_secret_free(self) -> None:
        with patch("urllib.request.urlopen") as mock_urlopen:
            r_get = self.client.get("/healthz")
            r_slash = self.client.get("/healthz/")
            r_head = self.client.head("/healthz")

        self.assertEqual(r_get.status_code, 200)
        self.assertEqual(r_slash.status_code, 200)
        self.assertEqual(r_head.status_code, 200)
        payload = r_get.json()
        self.assertEqual(payload, {"status": "ok"})
        self.assertEqual(set(payload.keys()), {"status"})
        mock_urlopen.assert_not_called()

    @override_settings(
        ALLOWED_HOSTS=["testserver"],
        SECURE_SSL_REDIRECT=True,
        SECURE_REDIRECT_EXEMPT=[r"^healthz/?$", r"^api/v1/health/?$"],
        SECURE_PROXY_SSL_HEADER=("HTTP_X_FORWARDED_PROTO", "https"),
    )
    def test_healthz_exempt_from_ssl_redirect_for_cloud_run_probe(self) -> None:
        resp = self.client.get("/healthz")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"status": "ok"})

    def test_startup_validation_rejects_missing_and_empty_zoho_and_supabase_vars(self) -> None:
        secret_sentinels = (
            "prod_secret_sentinel_value_do_not_leak",
            "ci-only-db-pass",
            "supabase_service_role_sentinel",
            "supabase_jwt_secret_sentinel",
            "zoho_client_secret_sentinel",
            "zoho_refresh_token_sentinel",
            "zoho_webhook_secret_sentinel",
        )
        required_vars = (
            "SECRET_KEY",
            "DATABASE_URL",
            "SUPABASE_URL",
            "SUPABASE_SERVICE_ROLE_KEY",
            "SUPABASE_JWT_SECRET",
            "ZOHO_PAY_CLIENT_ID",
            "ZOHO_PAY_CLIENT_SECRET",
            "ZOHO_PAY_REFRESH_TOKEN",
            "ZOHO_PAY_ACCOUNT_ID",
            "ZOHO_PAY_WEBHOOK_SECRET",
        )
        for var_name in required_vars:
            missing_env = _valid_prod_env()
            missing_env.pop(var_name)
            with (
                self.assertLogs("config.startup_validation", level="CRITICAL") as cm,
                self.assertRaises(ImproperlyConfigured) as ctx,
            ):
                validate_startup_configuration(force=True, env=missing_env)
            msg = str(ctx.exception)
            self.assertIn(var_name, msg)
            for sentinel in secret_sentinels:
                self.assertNotIn(sentinel, msg)
                self.assertNotIn(sentinel, "\n".join(cm.output))

            blank_env = _valid_prod_env(**{var_name: "   "})
            with (
                self.assertLogs("config.startup_validation", level="CRITICAL"),
                self.assertRaises(ImproperlyConfigured) as ctx_blank,
            ):
                validate_startup_configuration(force=True, env=blank_env)
            self.assertIn(var_name, str(ctx_blank.exception))

        # Explicit blank ZOHO_PAY_BASE_URL must also fail fast
        blank_base_env = _valid_prod_env(ZOHO_PAY_BASE_URL="   ")
        with (
            self.assertLogs("config.startup_validation", level="CRITICAL"),
            self.assertRaises(ImproperlyConfigured) as ctx_base,
        ):
            validate_startup_configuration(force=True, env=blank_base_env)
        self.assertIn("ZOHO_PAY_BASE_URL", str(ctx_base.exception))

    def test_startup_validation_rejects_invalid_structured_values(self) -> None:
        invalid_cases = [
            ("SUPABASE_URL", "not-a-url"),
            ("SUPABASE_URL", "http://project.supabase.co"),
            ("ZOHO_PAY_BASE_URL", "http://payments.zoho.in/api/v1"),
            ("ZOHO_PAY_OAUTH_URL", "ftp://accounts.zoho.in/oauth/v2/token"),
            ("DATABASE_URL", "sqlite:///db.sqlite3"),
            ("DB_CONN_MAX_AGE", "60"),
            ("DB_CONN_MAX_AGE", "abc"),
            ("NUM_PROXIES", "-1"),
            ("REDIS_URL", "http://cache.internal:6379/0"),
            ("PAYMENT_INTENT_USER_RATE", "invalid-rate"),
            ("ZOHO_WEBHOOK_IP_RATE", "0/minute"),
        ]
        for key, bad_val in invalid_cases:
            bad_env = _valid_prod_env(**{key: bad_val})
            with (
                self.assertLogs("config.startup_validation", level="CRITICAL"),
                self.assertRaises(ImproperlyConfigured) as ctx,
            ):
                validate_startup_configuration(force=True, env=bad_env)
            self.assertIn(key, str(ctx.exception))

    def test_startup_validation_succeeds_with_valid_config_and_logs_cache_notice_safely(self) -> None:
        valid_no_redis = _valid_prod_env()
        with self.assertLogs("config.startup_validation", level="WARNING") as cm:
            validate_startup_configuration(force=True, env=valid_no_redis)
        self.assertIn("REDIS_URL", "\n".join(cm.output))
        self.assertNotIn("zoho_client_secret_sentinel", "\n".join(cm.output))
        self.assertNotIn("supabase_service_role_sentinel", "\n".join(cm.output))

        valid_with_redis = _valid_prod_env(REDIS_URL="rediss://redis.internal:6380/0")
        validate_startup_configuration(force=True, env=valid_with_redis)

    def test_wsgi_fails_fast_without_secrets_and_check_deploy_still_works(self) -> None:
        # Clean isolated env missing ZOHO_PAY_CLIENT_ID -> gunicorn/wsgi boot must abort
        bad_env = {
            **os.environ,
            **_valid_prod_env(),
        }
        bad_env.pop("ZOHO_PAY_CLIENT_ID", None)
        proc_fail = subprocess.run(
            [sys.executable, "-c", "import config.wsgi"],
            cwd=str(BASE_DIR),
            env=bad_env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(proc_fail.returncode, 0)
        self.assertIn("ZOHO_PAY_CLIENT_ID", proc_fail.stderr)
        self.assertNotIn("zoho_client_secret_sentinel", proc_fail.stderr)
        self.assertNotIn("supabase_service_role_sentinel", proc_fail.stderr)

        # Valid env -> wsgi boots cleanly
        good_env = {**os.environ, **_valid_prod_env()}
        proc_ok = subprocess.run(
            [sys.executable, "-c", "import config.wsgi"],
            cwd=str(BASE_DIR),
            env=good_env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc_ok.returncode, 0, proc_ok.stderr)

        # CI-style management command (DEBUG=False without Zoho/Supabase runtime secrets) keeps working
        ci_deploy_env = {
            **os.environ,
            "DEBUG": "False",
            "SECRET_KEY": "ci-only-secret-key-not-for-production",
            "PAYMENT_WEBHOOK_SECRET": "ci-only-webhook-secret",
            "ALLOWED_HOSTS": "localhost,127.0.0.1,testserver",
        }
        ci_deploy_env.pop("DATABASE_URL", None)
        for k in list(ci_deploy_env.keys()):
            if k.startswith(("ZOHO_PAY_", "SUPABASE_")):
                ci_deploy_env.pop(k, None)
        proc_check = subprocess.run(
            [sys.executable, "manage.py", "check", "--deploy", "--fail-level", "ERROR"],
            cwd=str(BASE_DIR),
            env=ci_deploy_env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc_check.returncode, 0, proc_check.stderr)

    def test_database_pooler_and_shared_cache_settings(self) -> None:
        import config.settings as project_settings

        prod_env = _valid_prod_env(
            DATABASE_URL="postgresql://aws-0-ap-south-1.pooler.supabase.com:6543/postgres",
            REDIS_URL="rediss://redis.internal:6380/0",
            PAYMENT_INTENT_USER_RATE="15/minute",
            PAYMENT_INTENT_IP_RATE="45/minute",
            ZOHO_WEBHOOK_IP_RATE="90/minute",
        )
        try:
            with patch.dict(os.environ, prod_env, clear=True):
                reloaded = importlib.reload(project_settings)
                db = reloaded.DATABASES["default"]
                self.assertEqual(db["ENGINE"], "django.db.backends.postgresql")
                self.assertEqual(db["CONN_MAX_AGE"], 0)
                self.assertIs(db["DISABLE_SERVER_SIDE_CURSORS"], True)
                self.assertEqual(db["OPTIONS"].get("sslmode"), "require")
                self.assertEqual(reloaded.REST_FRAMEWORK["NUM_PROXIES"], 1)
                self.assertEqual(reloaded.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]["payment_intent_user"], "15/m")
                self.assertEqual(reloaded.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]["payment_intent_ip"], "45/m")
                self.assertEqual(reloaded.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]["zoho_webhook_ip"], "90/m")
                self.assertEqual(
                    reloaded.CACHES["default"]["BACKEND"],
                    "django.core.cache.backends.redis.RedisCache",
                )
                self.assertEqual(
                    reloaded.CACHES["default"]["LOCATION"],
                    "rediss://redis.internal:6380/0",
                )

            with (
                patch.dict(
                    os.environ,
                    _valid_prod_env(DB_CONN_MAX_AGE="300"),
                    clear=True,
                ),
                self.assertRaises(ImproperlyConfigured),
            ):
                importlib.reload(project_settings)
        finally:
            importlib.reload(project_settings)


class _AnonymousPermittedIntentCreateView(PaymentIntentCreateView):
    """Test-only view subclass allowing unauthenticated callers to verify IP throttle execution."""

    authentication_classes: tuple = ()
    permission_classes = (AllowAny,)


@override_settings(
    SUPABASE_JWT_SECRET=TEST_JWT_SECRET,
    SUPABASE_URL="",
    SECURE_SSL_REDIRECT=False,
)
class PaymentAndWebhookRateLimitingTests(APITestCase):
    """6B-05 / OPS-01 tests for payment intent and Zoho webhook throttling."""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        is_pg = connection.vendor == "postgresql"
        with connection.cursor() as cursor:
            for ddl in _build_ddl_statements(is_pg):
                cursor.execute(ddl)
            for ddl in _build_local_payment_ddl(is_pg):
                cursor.execute(ddl)

    @classmethod
    def tearDownClass(cls) -> None:
        with connection.cursor() as cursor:
            if connection.vendor == "postgresql":
                cursor.execute("DROP TABLE IF EXISTS payment_webhook_events CASCADE")
                cursor.execute("DROP TABLE IF EXISTS payment_intents CASCADE")
            else:
                cursor.execute("DROP TABLE IF EXISTS payment_webhook_events")
                cursor.execute("DROP TABLE IF EXISTS payment_intents")
        super().tearDownClass()

    def setUp(self) -> None:
        super().setUp()
        cache.clear()
        now = datetime.now(UTC)
        self.tenant_id = uuid.uuid4()
        self.canteen_id = uuid.uuid4()
        self.student_id = uuid.uuid4()
        self.other_student_id = uuid.uuid4()

        PublicTenant.objects.create(
            id=self.tenant_id,
            name="Uni Throttle",
            slug="throttle-uni",
            is_active=True,
            created_at=now,
            updated_at=now,
        )
        PublicTenantSettings.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            display_name="Uni Throttle",
        )
        PublicCanteen.objects.create(
            id=self.canteen_id,
            tenant_id=self.tenant_id,
            name="Main Canteen",
            code="MAIN",
            is_active=True,
        )
        PublicProfile.objects.create(
            id=self.student_id,
            name="User One",
            role="STUDENT",
            tenant_id=self.tenant_id,
            must_change_password=False,
        )
        PublicProfile.objects.create(
            id=self.other_student_id,
            name="User Two",
            role="STUDENT",
            tenant_id=self.tenant_id,
            must_change_password=False,
        )
        PublicLunchSlotConfig.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            service_start_time="11:30",
            service_end_time="14:00",
            slot_capacities={"12:00": 20},
            default_slot_capacity=20,
            max_concurrent_orders=20,
        )
        PublicCanteenTaxConfig.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            gst_rate_percent=Decimal("5.00"),
            is_tax_inclusive=True,
            gstin="",
        )
        self.product = PublicInvProduct.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            product_name="Dosa Stock",
            product_type="PREPARED",
            selling_price=Decimal("75.00"),
            current_stock=20,
        )
        self.menu_item = PublicMenuItem.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            name="Masala Dosa",
            veg_non_veg="VEG",
            is_sold_out=False,
            price=Decimal("75.00"),
            prep_time_minutes=10,
            category="Meals",
            inv_product_id=self.product.id,
        )
        self.student_headers = {
            "HTTP_AUTHORIZATION": f"Bearer {_make_jwt(self.student_id, 'u1@uni.edu')}",
            "HTTP_X_TENANT_SLUG": "throttle-uni",
        }
        self.other_student_headers = {
            "HTTP_AUTHORIZATION": f"Bearer {_make_jwt(self.other_student_id, 'u2@uni.edu')}",
            "HTTP_X_TENANT_SLUG": "throttle-uni",
        }
        self.fixed_utc = datetime(2026, 12, 3, 10, 30, tzinfo=IST).astimezone(UTC)

    def tearDown(self) -> None:
        cache.clear()
        super().tearDown()

    def _payload(self, qty: int = 1) -> dict:
        return {
            "canteen_id": str(self.canteen_id),
            "pickup_slot": "12:00",
            "items": [{"menu_item_id": str(self.menu_item.id), "quantity": qty}],
        }

    def test_payment_intent_per_user_rate_limit_and_idempotency(self) -> None:
        fake_gateway = _MockGateway()
        with (
            override_settings(
                REST_FRAMEWORK={
                    "DEFAULT_THROTTLE_RATES": {
                        "payment_intent_user": "2/minute",
                        "payment_intent_ip": "10/minute",
                        "zoho_webhook_ip": "120/minute",
                    },
                    "NUM_PROXIES": 0,
                }
            ),
            patch("application.payments.use_cases.datetime") as mock_dt,
            patch("interface.v1.payments.views.build_payment_use_cases") as mock_build,
        ):
            mock_dt.now.return_value = self.fixed_utc
            mock_dt.fromisoformat = datetime.fromisoformat
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            mock_build.side_effect = lambda **kw: real_build_payment_use_cases(
                gateway=fake_gateway, **kw
            )

            # 1st request (idempotent replay check included) -> 201
            key_1 = str(uuid.uuid4())
            r1 = self.client.post(
                "/api/v1/payments/intents",
                self._payload(1),
                format="json",
                HTTP_IDEMPOTENCY_KEY=key_1,
                REMOTE_ADDR="198.51.100.1",
                **self.student_headers,
            )
            self.assertEqual(r1.status_code, status.HTTP_201_CREATED)

            # 2nd request from a different IP with same key -> exact replay 200
            r1_replay = self.client.post(
                "/api/v1/payments/intents",
                self._payload(1),
                format="json",
                HTTP_IDEMPOTENCY_KEY=key_1,
                REMOTE_ADDR="198.51.100.2",
                **self.student_headers,
            )
            self.assertEqual(r1_replay.status_code, status.HTTP_200_OK)
            self.assertEqual(len(fake_gateway.create_calls), 1)

            # 3rd request by same user switching to yet another IP exceeds 2/minute user limit -> 429
            intents_before = PaymentIntentModel.objects.count()
            stock_before = PublicInvProduct.objects.get(id=self.product.id).current_stock
            gw_calls_before = len(fake_gateway.create_calls)

            r_throttled = self.client.post(
                "/api/v1/payments/intents",
                self._payload(1),
                format="json",
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                REMOTE_ADDR="198.51.100.3",
                **self.student_headers,
            )
            self.assertEqual(r_throttled.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
            self.assertIn("Retry-After", r_throttled.headers)
            self.assertGreaterEqual(int(r_throttled.headers["Retry-After"]), 1)
            self.assertNotIn(str(self.student_id), json.dumps(r_throttled.data))
            self.assertNotIn("198.51.100.3", json.dumps(r_throttled.data))
            self.assertEqual(PaymentIntentModel.objects.count(), intents_before)
            self.assertEqual(
                PublicInvProduct.objects.get(id=self.product.id).current_stock,
                stock_before,
            )
            self.assertEqual(len(fake_gateway.create_calls), gw_calls_before)

    def test_payment_intent_per_ip_rate_limit_across_multiple_users_and_anonymous(self) -> None:
        fake_gateway = _MockGateway()
        with (
            override_settings(
                REST_FRAMEWORK={
                    "DEFAULT_THROTTLE_RATES": {
                        "payment_intent_user": "20/minute",
                        "payment_intent_ip": "2/minute",
                        "zoho_webhook_ip": "120/minute",
                    },
                    "NUM_PROXIES": 0,
                }
            ),
            patch("application.payments.use_cases.datetime") as mock_dt,
            patch("interface.v1.payments.views.build_payment_use_cases") as mock_build,
        ):
            mock_dt.now.return_value = self.fixed_utc
            mock_dt.fromisoformat = datetime.fromisoformat
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            mock_build.side_effect = lambda **kw: real_build_payment_use_cases(
                gateway=fake_gateway, **kw
            )

            # User 1 from shared IP -> 201
            r_u1 = self.client.post(
                "/api/v1/payments/intents",
                self._payload(1),
                format="json",
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                REMOTE_ADDR="203.0.113.50",
                **self.student_headers,
            )
            self.assertEqual(r_u1.status_code, status.HTTP_201_CREATED)

            # User 2 from same shared IP -> 201
            r_u2 = self.client.post(
                "/api/v1/payments/intents",
                self._payload(1),
                format="json",
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                REMOTE_ADDR="203.0.113.50",
                **self.other_student_headers,
            )
            self.assertEqual(r_u2.status_code, status.HTTP_201_CREATED)

            # 3rd request from same IP (even by User 1 below their user limit) -> 429
            intents_before = PaymentIntentModel.objects.count()
            stock_before = PublicInvProduct.objects.get(id=self.product.id).current_stock
            gw_calls_before = len(fake_gateway.create_calls)

            r_ip_blocked = self.client.post(
                "/api/v1/payments/intents",
                self._payload(1),
                format="json",
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                REMOTE_ADDR="203.0.113.50",
                **self.student_headers,
            )
            self.assertEqual(r_ip_blocked.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
            self.assertIn("Retry-After", r_ip_blocked.headers)
            self.assertEqual(PaymentIntentModel.objects.count(), intents_before)
            self.assertEqual(
                PublicInvProduct.objects.get(id=self.product.id).current_stock,
                stock_before,
            )
            self.assertEqual(len(fake_gateway.create_calls), gw_calls_before)

            # Anonymous request on real endpoint -> 401 (no stock/intent created)
            r_anon = self.client.post(
                "/api/v1/payments/intents",
                self._payload(1),
                format="json",
                REMOTE_ADDR="203.0.113.50",
            )
            self.assertEqual(r_anon.status_code, status.HTTP_401_UNAUTHORIZED)

            # Anonymous request when endpoint permits unauthenticated access -> subject to IP throttle (429)
            rf = RequestFactory()
            anon_req = rf.post(
                "/api/v1/payments/intents",
                data="{}",
                content_type="application/json",
                REMOTE_ADDR="203.0.113.50",
            )
            anon_view = _AnonymousPermittedIntentCreateView.as_view()
            r_anon_throttled = anon_view(anon_req)
            self.assertEqual(r_anon_throttled.status_code, status.HTTP_429_TOO_MANY_REQUESTS)

    def test_zoho_webhook_ip_throttle_preserves_signature_idempotency_and_retries(self) -> None:
        webhook_secret = "wh_throttle_test_secret"
        fake_gateway = _MockGateway()

        def sign(body: bytes, ts: str = "1733550999000") -> str:
            digest = hmac.new(
                webhook_secret.encode("utf-8"),
                f"{ts}.".encode() + body,
                hashlib.sha256,
            ).hexdigest()
            return f"t={ts},v={digest}"

        with (
            override_settings(
                ZOHO_PAY_WEBHOOK_SECRET=webhook_secret,
                REST_FRAMEWORK={
                    "DEFAULT_THROTTLE_RATES": {
                        "payment_intent_user": "10/minute",
                        "payment_intent_ip": "60/minute",
                        "zoho_webhook_ip": "3/minute",
                    },
                    "NUM_PROXIES": 0,
                },
            ),
            patch(
                "domain.payments.webhook_security.time.time_ns",
                return_value=1733550999000 * 1_000_000,
            ),
            patch("application.payments.use_cases.datetime") as mock_dt,
            patch("interface.v1.payments.views.build_payment_use_cases") as mock_build,
        ):
            mock_dt.now.return_value = self.fixed_utc
            mock_dt.fromisoformat = datetime.fromisoformat
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            mock_build.side_effect = lambda **kw: real_build_payment_use_cases(
                gateway=fake_gateway, **kw
            )

            r_intent = self.client.post(
                "/api/v1/payments/intents",
                self._payload(1),
                format="json",
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                **self.student_headers,
            )
            intent = PaymentIntentModel.objects.get(id=r_intent.data["intent_id"])

            valid_body = json.dumps(
                {
                    "event_id": "evt_rl_1",
                    "event_type": "payment_succeeded",
                    "event_object": {
                        "payments_session": {
                            "reference_id": intent.provider_order_id,
                            "status": "PAID",
                            "amount_paise": 7500,
                            "currency": "INR",
                        }
                    },
                }
            ).encode("utf-8")

            # 1) Invalid signature below limit still rejected with 401
            r_bad_sig = self.client.post(
                "/api/v1/payments/webhooks/zoho",
                data=valid_body,
                content_type="application/json",
                HTTP_X_ZOHO_WEBHOOK_SIGNATURE="t=1733550999000,v=" + ("0" * 64),
                REMOTE_ADDR="198.51.100.80",
            )
            self.assertEqual(r_bad_sig.status_code, status.HTTP_401_UNAUTHORIZED)

            # 2) Valid signed webhook processed -> PAID
            r_ok = self.client.post(
                "/api/v1/payments/webhooks/zoho",
                data=valid_body,
                content_type="application/json",
                HTTP_X_ZOHO_WEBHOOK_SIGNATURE=sign(valid_body),
                REMOTE_ADDR="198.51.100.80",
            )
            self.assertEqual(r_ok.status_code, status.HTTP_200_OK)
            self.assertEqual(r_ok.data["status"], "PAID")

            # 3) Legitimate retry -> duplicate=True 200 OK
            r_dup = self.client.post(
                "/api/v1/payments/webhooks/zoho",
                data=valid_body,
                content_type="application/json",
                HTTP_X_ZOHO_WEBHOOK_SIGNATURE=sign(valid_body),
                REMOTE_ADDR="198.51.100.80",
            )
            self.assertEqual(r_dup.status_code, status.HTTP_200_OK)
            self.assertTrue(r_dup.data["duplicate"])

            # 4) 4th request from same webhook IP exceeds 3/minute -> 429 + Retry-After
            r_wh_429 = self.client.post(
                "/api/v1/payments/webhooks/zoho",
                data=valid_body,
                content_type="application/json",
                HTTP_X_ZOHO_WEBHOOK_SIGNATURE=sign(valid_body),
                REMOTE_ADDR="198.51.100.80",
            )
            self.assertEqual(r_wh_429.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
            self.assertIn("Retry-After", r_wh_429.headers)

        # Verify default 120/minute webhook rate supports multiple legitimate retries cleanly
        cache.clear()
        with (
            override_settings(
                ZOHO_PAY_WEBHOOK_SECRET=webhook_secret,
                REST_FRAMEWORK={
                    "DEFAULT_THROTTLE_RATES": {
                        "payment_intent_user": "10/minute",
                        "payment_intent_ip": "60/minute",
                        "zoho_webhook_ip": "120/minute",
                    },
                    "NUM_PROXIES": 0,
                },
            ),
            patch(
                "domain.payments.webhook_security.time.time_ns",
                return_value=1733550999000 * 1_000_000,
            ),
        ):
            for _ in range(10):
                r_retry = self.client.post(
                    "/api/v1/payments/webhooks/zoho",
                    data=valid_body,
                    content_type="application/json",
                    HTTP_X_ZOHO_WEBHOOK_SIGNATURE=sign(valid_body),
                    REMOTE_ADDR="198.51.100.81",
                )
                self.assertEqual(r_retry.status_code, status.HTTP_200_OK)
                self.assertTrue(r_retry.data["duplicate"])

    def test_cloud_run_proxy_ip_extraction_and_spoofed_xff_prevention(self) -> None:
        rf = RequestFactory()
        fake_gateway = _MockGateway()

        with override_settings(REST_FRAMEWORK={"NUM_PROXIES": 1}):
            req_spoofed = rf.post(
                "/api/v1/payments/intents",
                HTTP_X_FORWARDED_FOR="1.1.1.1, 203.0.113.99",
                REMOTE_ADDR="10.128.0.5",
            )
            self.assertEqual(get_trusted_client_ip(req_spoofed), "203.0.113.99")

            # Invalid header value falls back safely to REMOTE_ADDR
            req_bad = rf.post(
                "/api/v1/payments/intents",
                HTTP_X_FORWARDED_FOR="not-an-ip",
                REMOTE_ADDR="10.128.0.5",
            )
            self.assertEqual(get_trusted_client_ip(req_bad), "10.128.0.5")

        with override_settings(REST_FRAMEWORK={"NUM_PROXIES": 0}):
            req_direct = rf.post(
                "/api/v1/payments/intents",
                HTTP_X_FORWARDED_FOR="1.1.1.1",
                REMOTE_ADDR="198.51.100.44",
            )
            self.assertEqual(get_trusted_client_ip(req_direct), "198.51.100.44")

        # Spoofing leftmost XFF entries behind Cloud Run (NUM_PROXIES=1) cannot bypass 2/minute IP limit
        with (
            override_settings(
                REST_FRAMEWORK={
                    "DEFAULT_THROTTLE_RATES": {
                        "payment_intent_user": "20/minute",
                        "payment_intent_ip": "2/minute",
                        "zoho_webhook_ip": "120/minute",
                    },
                    "NUM_PROXIES": 1,
                }
            ),
            patch("application.payments.use_cases.datetime") as mock_dt,
            patch("interface.v1.payments.views.build_payment_use_cases") as mock_build,
        ):
            mock_dt.now.return_value = self.fixed_utc
            mock_dt.fromisoformat = datetime.fromisoformat
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            mock_build.side_effect = lambda **kw: real_build_payment_use_cases(
                gateway=fake_gateway, **kw
            )

            for idx, spoof in enumerate(("1.1.1.1", "8.8.8.8", "9.9.9.9")):
                resp = self.client.post(
                    "/api/v1/payments/intents",
                    self._payload(1),
                    format="json",
                    HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                    HTTP_X_FORWARDED_FOR=f"{spoof}, 203.0.113.77",
                    REMOTE_ADDR="10.128.0.10",
                    **self.student_headers,
                )
                expected = status.HTTP_429_TOO_MANY_REQUESTS if idx == 2 else status.HTTP_201_CREATED
                self.assertEqual(resp.status_code, expected)

    def test_shared_cache_across_instances_hashed_keys_and_outage_policy(self) -> None:
        # Simulate database connectivity + pooler query working in active test environment
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            self.assertEqual(cursor.fetchone()[0], 1)

        # Two separate LocMemCache client instances pointing to the exact same backing store
        instance_a_cache = LocMemCache("shared-cloud-run-throttle", {})
        instance_b_cache = LocMemCache("shared-cloud-run-throttle", {})
        instance_a_cache.clear()

        webhook_secret = "wh_shared_cache_secret"
        fake_gw = _MockGateway()
        with (
            patch("application.payments.use_cases.datetime") as mock_dt,
            patch("interface.v1.payments.views.build_payment_use_cases") as mock_build,
        ):
            mock_dt.now.return_value = self.fixed_utc
            mock_dt.fromisoformat = datetime.fromisoformat
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            mock_build.side_effect = lambda **kw: real_build_payment_use_cases(
                gateway=fake_gw, **kw
            )
            r_seed = self.client.post(
                "/api/v1/payments/intents",
                self._payload(1),
                format="json",
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                **self.student_headers,
            )
        self.assertEqual(r_seed.status_code, status.HTTP_201_CREATED)
        intent = PaymentIntentModel.objects.get(id=r_seed.data["intent_id"])

        payload = json.dumps(
            {
                "event_id": "evt_shared_1",
                "event_type": "payment_failed",
                "event_object": {
                    "payments_session": {
                        "reference_id": intent.provider_order_id,
                        "status": "FAILED",
                    }
                },
            }
        ).encode("utf-8")
        sig = hmac.new(webhook_secret.encode(), b"1733550999000." + payload, hashlib.sha256).hexdigest()
        header = f"t=1733550999000,v={sig}"

        with (
            override_settings(
                ZOHO_PAY_WEBHOOK_SECRET=webhook_secret,
                REST_FRAMEWORK={
                    "DEFAULT_THROTTLE_RATES": {
                        "payment_intent_user": "10/minute",
                        "payment_intent_ip": "60/minute",
                        "zoho_webhook_ip": "2/minute",
                    },
                    "NUM_PROXIES": 0,
                },
            ),
            patch(
                "domain.payments.webhook_security.time.time_ns",
                return_value=1733550999000 * 1_000_000,
            ),
        ):
            # Instance A handles request 1 -> 200
            with patch("interface.v1.payments.throttles.caches", {"default": instance_a_cache}):
                r1 = self.client.post(
                    "/api/v1/payments/webhooks/zoho",
                    data=payload,
                    content_type="application/json",
                    HTTP_X_ZOHO_WEBHOOK_SIGNATURE=header,
                    REMOTE_ADDR="198.51.100.90",
                )
            self.assertEqual(r1.status_code, status.HTTP_200_OK)

            # Instance B handles requests 2 & 3 -> 2nd succeeds (duplicate event), 3rd returns 429 globally
            with patch("interface.v1.payments.throttles.caches", {"default": instance_b_cache}):
                r2 = self.client.post(
                    "/api/v1/payments/webhooks/zoho",
                    data=payload,
                    content_type="application/json",
                    HTTP_X_ZOHO_WEBHOOK_SIGNATURE=header,
                    REMOTE_ADDR="198.51.100.90",
                )
                r3 = self.client.post(
                    "/api/v1/payments/webhooks/zoho",
                    data=payload,
                    content_type="application/json",
                    HTTP_X_ZOHO_WEBHOOK_SIGNATURE=header,
                    REMOTE_ADDR="198.51.100.90",
                )
            self.assertEqual(r2.status_code, status.HTTP_200_OK)
            self.assertEqual(r3.status_code, status.HTTP_429_TOO_MANY_REQUESTS)

            # Verify stored cache keys are hashed and never contain raw IP or raw user UUID
            for k in instance_a_cache._cache:
                self.assertNotIn("198.51.100.90", k)
                self.assertNotIn(str(self.student_id), k)

        # Verify anonymous IP throttle hashed keys never expose raw IP
        rf = RequestFactory()
        ip_throttle = PaymentIntentIPThrottle()
        anon_req = rf.post("/api/v1/payments/intents", REMOTE_ADDR="198.51.100.91")
        with patch("interface.v1.payments.throttles.caches", {"default": instance_a_cache}):
            self.assertTrue(ip_throttle.allow_request(anon_req, object()))
        for k in instance_a_cache._cache:
            self.assertNotIn("198.51.100.91", k)

        # Verify cache outage policy: THROTTLE_FAIL_OPEN=True fails open and logs safely; False fails closed (429)
        broken_cache = MagicMock()
        broken_cache.add.side_effect = ConnectionError("Redis unreachable")
        fake_gateway = _MockGateway()

        with (
            override_settings(
                THROTTLE_FAIL_OPEN=True,
                REST_FRAMEWORK={
                    "DEFAULT_THROTTLE_RATES": {
                        "payment_intent_user": "2/minute",
                        "payment_intent_ip": "2/minute",
                        "zoho_webhook_ip": "2/minute",
                    },
                    "NUM_PROXIES": 0,
                },
            ),
            patch("interface.v1.payments.throttles.caches", {"default": broken_cache}),
            patch("application.payments.use_cases.datetime") as mock_dt,
            patch("interface.v1.payments.views.build_payment_use_cases") as mock_build,
            self.assertLogs("interface.v1.payments.throttles", level="WARNING") as cm_open,
        ):
            mock_dt.now.return_value = self.fixed_utc
            mock_dt.fromisoformat = datetime.fromisoformat
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            mock_build.side_effect = lambda **kw: real_build_payment_use_cases(
                gateway=fake_gateway, **kw
            )
            r_open = self.client.post(
                "/api/v1/payments/intents",
                self._payload(1),
                format="json",
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                REMOTE_ADDR="198.51.100.95",
                **self.student_headers,
            )
        self.assertEqual(r_open.status_code, status.HTTP_201_CREATED)
        log_output = "\n".join(cm_open.output)
        self.assertIn("ConnectionError", log_output)
        self.assertNotIn(str(self.student_id), log_output)
        self.assertNotIn("198.51.100.95", log_output)

        with (
            override_settings(
                THROTTLE_FAIL_OPEN=False,
                REST_FRAMEWORK={
                    "DEFAULT_THROTTLE_RATES": {
                        "payment_intent_user": "2/minute",
                        "payment_intent_ip": "2/minute",
                        "zoho_webhook_ip": "2/minute",
                    },
                    "NUM_PROXIES": 0,
                },
            ),
            patch("interface.v1.payments.throttles.caches", {"default": broken_cache}),
            self.assertLogs("interface.v1.payments.throttles", level="WARNING"),
        ):
            r_closed = self.client.post(
                "/api/v1/payments/intents",
                self._payload(1),
                format="json",
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                REMOTE_ADDR="198.51.100.96",
                **self.student_headers,
            )
        self.assertEqual(r_closed.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
