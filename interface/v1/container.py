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
from application.canteens.tag_special import TagItemAsSpecial
from application.canteens.toggle_sold_out import ToggleItemSoldOut
from application.orders.override_collection import ManualCollectionOverride
from application.orders.reset_otp import ResetOTPAttempts
from application.orders.verify_pickup import VerifyPickup
from application.tenants.use_cases import (
    CreateTenantUseCase,
    DeleteTenantCascadeUseCase,
    GetPlatformMetricsUseCase,
    ListTenantsUseCase,
    ToggleTenantStatusUseCase,
    UpdateTenantSettingsUseCase,
)
from infrastructure.persistence.handover_repositories import (
    DjangoMenuItemQuickMenuRepository,
    DjangoOrderHandoverRepository,
)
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
        "update_tenant_settings": UpdateTenantSettingsUseCase(
            DjangoUnitOfWork, tenant_repo, audit_repo
        ),
        "toggle_tenant_status": ToggleTenantStatusUseCase(
            DjangoUnitOfWork, tenant_repo, audit_repo, gateway
        ),
        "delete_tenant_cascade": DeleteTenantCascadeUseCase(
            DjangoUnitOfWork, tenant_repo, gateway
        ),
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


def build_dev4_use_cases(otp_secret_key: str | bytes | None = None):
    menu_repo = DjangoMenuItemQuickMenuRepository()
    handover_repo = DjangoOrderHandoverRepository()
    secret_key = (
        otp_secret_key
        if otp_secret_key is not None
        else (getattr(settings, "OTP_HMAC_SECRET", "") or settings.SECRET_KEY)
    )

    return {
        "tag_special": TagItemAsSpecial(DjangoUnitOfWork, menu_repo),
        "toggle_sold_out": ToggleItemSoldOut(DjangoUnitOfWork, menu_repo),
        "verify_pickup": VerifyPickup(DjangoUnitOfWork, handover_repo, secret_key),
        "reset_otp": ResetOTPAttempts(DjangoUnitOfWork, handover_repo),
        "override_collection": ManualCollectionOverride(
            DjangoUnitOfWork, handover_repo
        ),
    }
