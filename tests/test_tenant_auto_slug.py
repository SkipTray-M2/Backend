"""Unit, concurrency, and API tests for PRD 5B automatic tenant slug generation."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path
import re
import threading
from unittest.mock import patch
import uuid

from django.db import connection
from django.test import SimpleTestCase, override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from application.tenants.use_cases import CreateTenantCommand, CreateTenantUseCase
from domain.common.exceptions import ConflictDomainException, SlugExistsException
from domain.tenants.entities import (
    TENANT_SLUG_REGEX,
    TenantEntity,
    TenantSettingsEntity,
    build_suffixed_tenant_slug,
    normalize_tenant_slug_base,
)
from infrastructure.persistence.models import PublicProfile, PublicTenant, PublicTenantSettings
from interface.v1.tests import _build_ddl_statements, _make_supabase_jwt

TEST_JWT_SECRET = "test-only-hs256-secret-32-bytes-minimum!"
SLUG_CONSTRAINT_REGEX = re.compile(r"^[a-z0-9-]+$")


class _ConcurrentRaceTenantRepo:
    """In-memory thread-safe repo simulating simultaneous race before DB unique check."""

    def __init__(self, *, stale_slug_exists: bool = False) -> None:
        self._lock = threading.Lock()
        self._slugs: set[str] = set()
        self.stale_slug_exists = stale_slug_exists

    def slug_exists(self, slug: str, *, exclude_tenant_id=None) -> bool:
        if self.stale_slug_exists:
            return False
        with self._lock:
            return slug in self._slugs

    def create_tenant_with_settings(self, *, tenant: TenantEntity, settings: TenantSettingsEntity) -> dict:
        with self._lock:
            if tenant.slug in self._slugs:
                raise SlugExistsException(tenant.slug)
            self._slugs.add(tenant.slug)
            return {
                "id": uuid.uuid4(),
                "name": tenant.name,
                "slug": tenant.slug,
                "display_name": settings.display_name,
                "is_active": tenant.is_active,
            }


class _NoopAuditRepo:
    def record_provisioning_event(self, **_kwargs) -> None:
        return None


class TenantAutoSlugUnitTests(SimpleTestCase):
    def test_normalization_rules_and_prd_examples(self) -> None:
        cases = (
            ("ABC University", "abc-university"),
            ("St. Mary's College", "st-marys-college"),
            ("Global Institute 2026", "global-institute-2026"),
            ("UNIVERSITY OF SCIENCE", "university-of-science"),
            ("ABC   Engineering College", "abc-engineering-college"),
            ("  ---Multi   Space & Symbols---  ", "multi-space-symbols"),
            ("École Polytechnique", "ecole-polytechnique"),
        )
        for display_name, expected in cases:
            slug = normalize_tenant_slug_base(display_name)
            self.assertEqual(slug, expected)
            self.assertRegex(slug, SLUG_CONSTRAINT_REGEX)
            self.assertRegex(slug, TENANT_SLUG_REGEX)

    def test_empty_and_short_display_names_use_valid_fallback(self) -> None:
        for raw in ("", "   ", "!!!@@@###", "---", "X", "AI"):
            slug = normalize_tenant_slug_base(raw)
            self.assertTrue(slug)
            self.assertRegex(slug, SLUG_CONSTRAINT_REGEX)
            self.assertRegex(slug, TENANT_SLUG_REGEX)

    def test_long_display_name_and_suffixed_slugs_respect_40_char_limit(self) -> None:
        long_name = "International University of Advanced Engineering Technology and Sciences"
        base = normalize_tenant_slug_base(long_name)
        self.assertLessEqual(len(base), 40)
        self.assertRegex(base, TENANT_SLUG_REGEX)
        for attempt in (1, 2, 10, 25):
            candidate = build_suffixed_tenant_slug(base, attempt)
            self.assertLessEqual(len(candidate), 40)
            self.assertRegex(candidate, SLUG_CONSTRAINT_REGEX)
            self.assertRegex(candidate, TENANT_SLUG_REGEX)

    def test_concurrent_creation_and_db_uniqueness_retry(self) -> None:
        repo = _ConcurrentRaceTenantRepo(stale_slug_exists=True)
        uc = CreateTenantUseCase(
            lambda: nullcontext(),
            repo,  # type: ignore[arg-type]
            _NoopAuditRepo(),  # type: ignore[arg-type]
        )
        actor_id = uuid.uuid4()

        def _create(_idx: int) -> str:
            res = uc.execute(
                CreateTenantCommand(
                    actor_id=actor_id,
                    actor_role="SUPER_ADMIN",
                    ip_address="127.0.0.1",
                    name="ABC University",
                    slug=None,
                    display_name="ABC University",
                )
            )
            return res["slug"]

        with ThreadPoolExecutor(max_workers=6) as pool:
            slugs = list(pool.map(_create, range(6)))

        self.assertEqual(len(slugs), len(set(slugs)))
        self.assertEqual(
            set(slugs),
            {
                "abc-university",
                "abc-university-2",
                "abc-university-3",
                "abc-university-4",
                "abc-university-5",
                "abc-university-6",
            },
        )

    def test_bounded_retry_raises_controlled_conflict_when_exhausted(self) -> None:
        class _AlwaysCollidingRepo:
            def slug_exists(self, slug: str, *, exclude_tenant_id=None) -> bool:
                return True

        uc = CreateTenantUseCase(
            lambda: nullcontext(),
            _AlwaysCollidingRepo(),  # type: ignore[arg-type]
            _NoopAuditRepo(),  # type: ignore[arg-type]
        )
        with self.assertRaises(ConflictDomainException) as ctx:
            uc.execute(
                CreateTenantCommand(
                    actor_id=uuid.uuid4(),
                    actor_role="SUPER_ADMIN",
                    ip_address="127.0.0.1",
                    name="ABC University",
                    slug=None,
                    display_name="ABC University",
                )
            )
        self.assertEqual(ctx.exception.code, "SLUG_GENERATION_CONFLICT")

    def test_schema_constraints_and_no_slug_migration(self) -> None:
        slug_field = PublicTenant._meta.get_field("slug")
        self.assertFalse(slug_field.null)
        self.assertFalse(slug_field.blank)
        self.assertTrue(slug_field.unique)

        base_dir = Path(__file__).resolve().parent.parent
        sql_0010 = (base_dir / "supabase" / "migrations" / "0010_guest_user_provisioning_and_expiry.sql").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("ALTER TABLE public.tenants", sql_0010)


@override_settings(SUPABASE_JWT_SECRET=TEST_JWT_SECRET, SUPABASE_URL="", SECURE_SSL_REDIRECT=False)
class TenantAutoSlugAPITests(APITestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with connection.cursor() as cursor:
            for ddl in _build_ddl_statements(connection.vendor == "postgresql"):
                cursor.execute(ddl)

    @classmethod
    def tearDownClass(cls):
        with connection.cursor() as cursor:
            if connection.vendor == "postgresql":
                cursor.execute("DROP TABLE IF EXISTS auth.users")
            for table in (
                "order_delay_logs",
                "order_security_audit_log",
                "admin_provisioning_audit_log",
                "strike_audit",
                "user_notifications",
                "user_devices",
                "user_favorites",
                "item_reviews",
                "order_otp_challenges",
                "order_items",
                "menu_items",
                "inv_daily_food",
                "inv_transactions",
                "inv_products",
                "canteen_daily_sequences",
                "canteen_tax_configs",
                "lunch_slot_configs",
                "orders",
                "canteens",
                "profiles",
                "tenant_settings",
                "tenants",
            ):
                cursor.execute(f"DROP TABLE IF EXISTS {table}")
        super().tearDownClass()

    def setUp(self) -> None:
        self.super_id = uuid.uuid4()
        PublicProfile.objects.create(
            id=self.super_id,
            name="Super Admin",
            role="SUPER_ADMIN",
            must_change_password=False,
        )
        self.token = _make_supabase_jwt(self.super_id, "super@skiptray.com")
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.token}")

    def test_create_tenant_with_omitted_slug_and_collision_suffixes(self) -> None:
        r1 = self.client.post(
            "/api/v1/tenants/",
            {"display_name": "ABC University"},
            format="json",
        )
        self.assertEqual(r1.status_code, status.HTTP_201_CREATED, msg=r1.data)
        self.assertEqual(r1.data["slug"], "abc-university")
        self.assertEqual(r1.data["settings"]["display_name"], "ABC University")
        self.assertRegex(r1.data["slug"], SLUG_CONSTRAINT_REGEX)

        r2 = self.client.post(
            "/api/v1/tenants/",
            {"name": "ABC University Two", "display_name": "ABC University"},
            format="json",
        )
        self.assertEqual(r2.status_code, status.HTTP_201_CREATED, msg=r2.data)
        self.assertEqual(r2.data["slug"], "abc-university-2")

        r3 = self.client.post(
            "/api/v1/tenants/",
            {"display_name": "ABC   University!!!"},
            format="json",
        )
        self.assertEqual(r3.status_code, status.HTTP_201_CREATED, msg=r3.data)
        self.assertEqual(r3.data["slug"], "abc-university-3")

        # Existing tenant slugs must remain completely unchanged.
        self.assertEqual(PublicTenant.objects.get(id=r1.data["id"]).slug, "abc-university")
        self.assertEqual(PublicTenant.objects.get(id=r2.data["id"]).slug, "abc-university-2")
        self.assertEqual(PublicTenantSettings.objects.get(tenant_id=r3.data["id"]).display_name, "ABC   University!!!")

    def test_explicit_slug_preserved_and_invalid_or_duplicate_rejected(self) -> None:
        r1 = self.client.post(
            "/api/v1/tenants/",
            {"name": "St Mary's", "display_name": "St. Mary's College", "slug": "custom-marys"},
            format="json",
        )
        self.assertEqual(r1.status_code, status.HTTP_201_CREATED)
        self.assertEqual(r1.data["slug"], "custom-marys")

        dup = self.client.post(
            "/api/v1/tenants/",
            {"name": "Another", "display_name": "Another Uni", "slug": "custom-marys"},
            format="json",
        )
        self.assertEqual(dup.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(dup.data["code"], "SLUG_EXISTS")

        invalid = self.client.post(
            "/api/v1/tenants/",
            {"name": "Bad", "display_name": "Bad Uni", "slug": "Bad_Slug!"},
            format="json",
        )
        self.assertEqual(invalid.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(invalid.data["code"], "INVALID_SLUG")

    def test_empty_normalized_display_name_uses_fallback_on_api(self) -> None:
        r1 = self.client.post(
            "/api/v1/tenants/",
            {"display_name": "!!! @@@ ###"},
            format="json",
        )
        self.assertEqual(r1.status_code, status.HTTP_201_CREATED, msg=r1.data)
        self.assertEqual(r1.data["slug"], "tenant")

        r2 = self.client.post(
            "/api/v1/super-admin/tenants",
            {"display_name": "%%%"},
            format="json",
        )
        self.assertEqual(r2.status_code, status.HTTP_201_CREATED, msg=r2.data)
        self.assertEqual(r2.data["slug"], "tenant-2")

    def test_concurrent_unique_constraint_retry_through_api(self) -> None:
        first = PublicTenant.objects.create(
            id=uuid.uuid4(),
            name="Race Uni Seed",
            slug="race-uni",
            is_active=True,
        )
        PublicTenantSettings.objects.create(
            id=uuid.uuid4(),
            tenant=first,
            display_name="Race Uni",
        )

        # Simulate race condition where slug_exists returns False for "race-uni" / "race-uni-2"
        # once while the DB unique constraint triggers SlugExistsException before succeeding.
        seen_calls: list[str] = []

        def _racy_slug_exists(slug: str, *, exclude_tenant_id=None) -> bool:
            seen_calls.append(slug)
            if slug == "race-uni" and seen_calls.count("race-uni") == 1:
                return False
            return PublicTenant.objects.filter(slug=slug).exists()

        with patch(
            "infrastructure.persistence.repositories.DjangoTenantRepository.slug_exists",
            side_effect=_racy_slug_exists,
        ):
            resp = self.client.post(
                "/api/v1/tenants/",
                {"display_name": "Race Uni"},
                format="json",
            )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED, msg=resp.data)
        self.assertEqual(resp.data["slug"], "race-uni-2")
        self.assertEqual(PublicTenant.objects.get(id=first.id).slug, "race-uni")
