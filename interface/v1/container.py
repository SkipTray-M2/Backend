"""Dependency wiring for PRD 5B use cases."""

from __future__ import annotations

from django.conf import settings

from application.accounts.use_cases import (
    ListUniAdminsUseCase,
    ProvisionTenantAdminUseCase,
)
from application.audit.use_cases import (
    ListProvisioningAuditLogsUseCase,
    ListSecurityAuditLogsUseCase,
)
from application.pickups.use_cases import (
    GetCanteenPickupQueueUseCase,
    GetStudentPickupTokenUseCase,
    IssuePickupTokenUseCase,
    VerifyPickupTokenUseCase,
)
from application.tenants.use_cases import (
    CreateTenantUseCase,
    DeleteTenantCascadeUseCase,
    GetPlatformMetricsUseCase,
    ListTenantsUseCase,
    ToggleTenantStatusUseCase,
    UpdateTenantSettingsUseCase,
)
from infrastructure.persistence.pickup_repository import DjangoPickupRepository
from infrastructure.persistence.repositories import (
    DjangoAccountRepository,
    DjangoAuditLogRepository,
    DjangoTenantRepository,
)
from infrastructure.persistence.uow import DjangoUnitOfWork
from infrastructure.supabase.client import SupabaseAdminClient


def build_use_cases(auth_gateway=None):
    tenant_repo = DjangoTenantRepository()
    account_repo = DjangoAccountRepository()
    audit_repo = DjangoAuditLogRepository()
    gateway = auth_gateway or SupabaseAdminClient()

    return {
        "get_platform_metrics": GetPlatformMetricsUseCase(tenant_repo),
        "list_tenants": ListTenantsUseCase(tenant_repo),
        "create_tenant": CreateTenantUseCase(DjangoUnitOfWork, tenant_repo, audit_repo),
        "update_tenant_settings": UpdateTenantSettingsUseCase(DjangoUnitOfWork, tenant_repo, audit_repo),
        "toggle_tenant_status": ToggleTenantStatusUseCase(DjangoUnitOfWork, tenant_repo, audit_repo, gateway),
        "delete_tenant_cascade": DeleteTenantCascadeUseCase(DjangoUnitOfWork, tenant_repo, gateway),
        "list_uni_admins": ListUniAdminsUseCase(account_repo),
        "provision_uni_admin": ProvisionTenantAdminUseCase(
            DjangoUnitOfWork,
            tenant_repo,
            account_repo,
            audit_repo,
            gateway,
        ),
        "list_provisioning_audit": ListProvisioningAuditLogsUseCase(audit_repo),
        "list_security_audit": ListSecurityAuditLogsUseCase(audit_repo),
    }


def build_pickup_use_cases():
    pickup_repo = DjangoPickupRepository()
    return {
        "issue_pickup_token": IssuePickupTokenUseCase(
            DjangoUnitOfWork,
            pickup_repo,
            settings.SECRET_KEY,
        ),
        "get_student_pickup_token": GetStudentPickupTokenUseCase(DjangoUnitOfWork, pickup_repo),
        "verify_pickup_token": VerifyPickupTokenUseCase(DjangoUnitOfWork, pickup_repo),
        "get_canteen_pickup_queue": GetCanteenPickupQueueUseCase(pickup_repo),
    }
