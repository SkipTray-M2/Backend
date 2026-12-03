"""Dependency wiring for PRD 5B and PRD 4B use cases."""

from __future__ import annotations

from application.accounts.complete_password_setup import (
    CompleteFirstLoginPasswordSetupUseCase,
)
from application.accounts.provision_canteen_admin import ProvisionCanteenAdminUseCase
from application.accounts.reset_strikes import (
    ListStudentStrikesUseCase,
    ResetStudentStrikesUseCase,
)
from application.accounts.use_cases import (
    ListUniAdminsUseCase,
    ProvisionTenantAdminUseCase,
)
from application.audit.query_tenant_audit import QueryTenantAuditUseCase
from application.audit.use_cases import (
    ListProvisioningAuditLogsUseCase,
    ListSecurityAuditLogsUseCase,
)
from application.canteens.create_canteen import (
    CreateCanteenUseCase,
    ListCanteensUseCase,
)
from application.canteens.delete_canteen import DeleteCanteenUseCase
from application.tenants.resolve_tenant import ResolveTenantUseCase
from application.tenants.update_settings import UpdateTenantSettingsUseCase as UniUpdateTenantSettingsUseCase
from application.tenants.use_cases import (
    CreateTenantUseCase,
    DeleteTenantCascadeUseCase,
    GetPlatformMetricsUseCase,
    ListTenantsUseCase,
    ToggleTenantStatusUseCase,
    UpdateTenantSettingsUseCase,
)
from infrastructure.persistence.repositories import (
    DjangoAccountRepository,
    DjangoAuditLogRepository,
    DjangoCanteenRepository,
    DjangoTenantRepository,
)
from infrastructure.persistence.uow import DjangoUnitOfWork
from infrastructure.supabase.client import SupabaseAdminClient


def build_use_cases(auth_gateway=None):
    tenant_repo = DjangoTenantRepository()
    canteen_repo = DjangoCanteenRepository()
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
        # PRD 4B University Governance
        "resolve_tenant": ResolveTenantUseCase(tenant_repo),
        "uni_update_tenant_settings": UniUpdateTenantSettingsUseCase(
            DjangoUnitOfWork,
            tenant_repo,
            audit_repo,
        ),
        "uni_list_canteens": ListCanteensUseCase(canteen_repo),
        "uni_create_canteen": CreateCanteenUseCase(DjangoUnitOfWork, canteen_repo, audit_repo),
        "uni_delete_canteen": DeleteCanteenUseCase(DjangoUnitOfWork, canteen_repo, audit_repo),
        "uni_complete_password_setup": CompleteFirstLoginPasswordSetupUseCase(
            DjangoUnitOfWork,
            account_repo,
            audit_repo,
            gateway,
        ),
        "uni_provision_canteen_admin": ProvisionCanteenAdminUseCase(
            DjangoUnitOfWork,
            canteen_repo,
            account_repo,
            audit_repo,
            gateway,
        ),
        "uni_list_strikes": ListStudentStrikesUseCase(account_repo),
        "uni_reset_strikes": ResetStudentStrikesUseCase(
            DjangoUnitOfWork,
            account_repo,
            audit_repo,
        ),
        "uni_query_audit": QueryTenantAuditUseCase(audit_repo),
    }
