"""Integration tests for RBAC guards, tenant isolation, and credential change enforcement."""

import pytest
from rest_framework.exceptions import PermissionDenied

from accounts.models import UserRole
from accounts.services import authenticate_tenant_user, provision_privileged_user
from canteens.services import update_tenant_branding
from tests.conftest import build_jwt_client


@pytest.mark.django_db
def test_uni_admin_cannot_access_another_tenant_branding(uni_admin_user, other_tenant):
    """UNI_ADMIN from demo-uni must be blocked from updating other-uni branding."""
    client = build_jwt_client(uni_admin_user, tenant_slug=other_tenant.slug)
    response = client.patch(
        "/api/canteens/tenants/branding/",
        {"display_name": "Hijacked University"},
        format="json",
    )
    assert response.status_code == 403


@pytest.mark.django_db
def test_uni_admin_cannot_modify_other_tenant_via_service(uni_admin_user, other_tenant):
    """Service-level tenant isolation rejects cross-tenant branding updates."""
    with pytest.raises(PermissionDenied):
        update_tenant_branding(
            actor=uni_admin_user,
            tenant=other_tenant,
            display_name="Hijacked",
        )


@pytest.mark.django_db
def test_student_cannot_update_tenant_branding(student_user, tenant):
    """STUDENT role is rejected with 403 on UNI_ADMIN endpoints."""
    client = build_jwt_client(student_user, tenant_slug=tenant.slug)
    response = client.patch(
        "/api/canteens/tenants/branding/",
        {"display_name": "Student Hack"},
        format="json",
    )
    assert response.status_code == 403


@pytest.mark.django_db
def test_student_cannot_provision_admin(student_user, tenant, rf):
    """STUDENT cannot provision privileged users."""
    request = rf.post("/api/accounts/provision-admin/")
    request.tenant = tenant
    with pytest.raises(PermissionDenied):
        provision_privileged_user(
            actor=student_user,
            request=request,
            email="newstaff@demo-uni.edu",
            password="Password123!",
            full_name="New Staff",
            role=UserRole.STAFF,
        )


@pytest.mark.django_db
def test_user_cannot_authenticate_against_wrong_tenant(student_user, other_tenant, rf):
    """Tenant-scoped login rejects credentials belonging to a different tenant."""
    request = rf.post("/api/accounts/login/")
    request.tenant = other_tenant
    with pytest.raises(PermissionDenied):
        authenticate_tenant_user(
            request=request,
            email=student_user.email,
            password="TestPassword123!",
        )


@pytest.mark.skip(reason="Kitchen queue endpoint (/api/v1/orders/kitchen-queue) is not yet present on feat/dev3-tests-docs-seed.")
def test_student_cannot_access_kitchen_queue():
    raise NotImplementedError


@pytest.mark.skip(reason="Canteen-scoped staff endpoints are not yet present on feat/dev3-tests-docs-seed.")
def test_staff_cannot_access_another_canteen():
    raise NotImplementedError


@pytest.mark.skip(reason="must_change_password field and guard are not yet present on accounts.User in feat/dev3-tests-docs-seed.")
def test_must_change_password_blocks_restricted_endpoints():
    raise NotImplementedError
