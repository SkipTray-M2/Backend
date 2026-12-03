"""Shared pytest fixtures for SkipTray V2 backend tests."""

import os
import uuid

import django
import pytest

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()

from rest_framework.test import APIClient  # noqa: E402
from rest_framework_simplejwt.tokens import RefreshToken  # noqa: E402

from accounts.models import User, UserRole  # noqa: E402
from tenants.models import Tenant, TenantSettings  # noqa: E402


def build_jwt_client(user: User, tenant_slug: str | None = None) -> APIClient:
    """Return an APIClient authenticated as `user` with optional tenant header."""
    client = APIClient()
    refresh = RefreshToken.for_user(user)
    refresh["role"] = user.role
    refresh["tenant_id"] = str(user.tenant_id) if user.tenant_id else None
    refresh["tenant_slug"] = user.tenant.slug if user.tenant else None
    refresh["canteen_id"] = str(user.canteen_id) if user.canteen_id else None
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {str(refresh.access_token)}")
    if tenant_slug:
        client.defaults["HTTP_X_TENANT_SLUG"] = tenant_slug
    return client


@pytest.fixture
def tenant(db) -> Tenant:
    t = Tenant.objects.create(name="Demo University", slug="demo-uni", is_active=True)
    TenantSettings.objects.create(
        tenant=t,
        display_name="Demo University",
        primary_color="#1B365D",
        timezone="Asia/Kolkata",
    )
    return t


@pytest.fixture
def other_tenant(db) -> Tenant:
    t = Tenant.objects.create(name="Other University", slug="other-uni", is_active=True)
    TenantSettings.objects.create(
        tenant=t,
        display_name="Other University",
        primary_color="#2B4C7E",
        timezone="Asia/Kolkata",
    )
    return t


@pytest.fixture
def student_user(db, tenant: Tenant) -> User:
    return User.objects.create_user(
        email="student@demo-uni.edu",
        password="TestPassword123!",
        full_name="Demo Student",
        role=UserRole.STUDENT,
        tenant=tenant,
    )


@pytest.fixture
def staff_user(db, tenant: Tenant) -> User:
    return User.objects.create_user(
        email="staff@demo-uni.edu",
        password="TestPassword123!",
        full_name="Demo Staff",
        role=UserRole.STAFF,
        tenant=tenant,
        canteen_id=uuid.uuid4(),
    )


@pytest.fixture
def canteen_admin_user(db, tenant: Tenant) -> User:
    return User.objects.create_user(
        email="canteen.admin@demo-uni.edu",
        password="TestPassword123!",
        full_name="Demo Canteen Admin",
        role=UserRole.CANTEEN_ADMIN,
        tenant=tenant,
        canteen_id=uuid.uuid4(),
    )


@pytest.fixture
def uni_admin_user(db, tenant: Tenant) -> User:
    return User.objects.create_user(
        email="uni.admin@demo-uni.edu",
        password="TestPassword123!",
        full_name="Demo Uni Admin",
        role=UserRole.UNI_ADMIN,
        tenant=tenant,
    )


@pytest.fixture
def super_admin_user(db) -> User:
    return User.objects.create_superuser(
        email="super.admin@skiptray.com",
        password="TestPassword123!",
        full_name="Platform Super Admin",
    )
