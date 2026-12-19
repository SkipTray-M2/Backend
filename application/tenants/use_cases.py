"""Application use cases for multi-tenant Super Admin governance."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
import logging
from typing import Any, Callable
from uuid import UUID

from application.common.uow import UnitOfWork
from application.ports import (
    AuditLogRepository,
    AuthOrphanAuditRepository,
    SupabaseAuthGateway,
    TenantRepository,
)
from domain.accounts.policies import verify_super_admin_access
from domain.common.exceptions import (
    ConflictDomainException,
    NotFoundDomainException,
    SlugExistsException,
    ValidationDomainException,
)

logger = logging.getLogger(__name__)

_VALID_ORPHAN_STATUSES = frozenset({"PENDING", "FAILED", "RESOLVED"})


def _format_safe_error(exc: Exception) -> str:
    msg = str(exc).strip()
    for sensitive in ("Bearer ", "apikey", "service_role", "eyJ"):
        if sensitive in msg:
            msg = "Redacted upstream auth error."
            break
    summary = f"{type(exc).__name__}: {msg}" if msg else type(exc).__name__
    return summary[:300]
from domain.tenants.entities import (
    TenantEntity,
    TenantSettingsEntity,
    build_suffixed_tenant_slug,
    ensure_no_active_orders,
    normalize_tenant_slug_base,
    validate_tenant_name,
    validate_tenant_slug,
)

_MAX_AUTO_SLUG_ATTEMPTS = 25


@dataclass(frozen=True)
class CreateTenantCommand:
    actor_id: UUID
    actor_role: str
    ip_address: str | None
    name: str
    slug: str | None = None
    display_name: str = ""
    logo_url: str = ""
    primary_color: str = "#1B365D"
    timezone: str = "Asia/Kolkata"
    actor_must_change_password: bool = False


@dataclass(frozen=True)
class UpdateTenantCommand:
    actor_id: UUID
    actor_role: str
    ip_address: str | None
    tenant_id: UUID
    name: str | None = None
    slug: str | None = None
    is_active: bool | None = None
    display_name: str | None = None
    logo_url: str | None = None
    primary_color: str | None = None
    timezone: str | None = None
    actor_must_change_password: bool = False


@dataclass(frozen=True)
class UpdateTenantSettingsCommand:
    actor_id: UUID
    actor_role: str
    ip_address: str | None
    tenant_id: UUID
    display_name: str
    logo_url: str = ""
    primary_color: str = "#1B365D"
    timezone: str = "Asia/Kolkata"
    actor_must_change_password: bool = False


@dataclass(frozen=True)
class ToggleTenantStatusCommand:
    actor_id: UUID
    actor_role: str
    ip_address: str | None
    tenant_id: UUID
    is_active: bool
    actor_must_change_password: bool = False


@dataclass(frozen=True)
class DeleteTenantCommand:
    actor_id: UUID
    actor_role: str
    tenant_id: UUID
    actor_must_change_password: bool = False


class GetPlatformMetricsUseCase:
    def __init__(self, tenant_repo: TenantRepository) -> None:
        self._tenant_repo = tenant_repo

    def execute(
        self,
        *,
        actor_role: str,
        actor_must_change_password: bool = False,
    ) -> dict[str, Any]:
        verify_super_admin_access(
            actor_role,
            must_change_password=actor_must_change_password,
        )
        return self._tenant_repo.get_platform_metrics()


class GetPlatformOverviewUseCase:
    def __init__(self, tenant_repo: TenantRepository) -> None:
        self._tenant_repo = tenant_repo

    def execute(
        self,
        *,
        actor_role: str,
        actor_must_change_password: bool = False,
    ) -> dict[str, Any]:
        verify_super_admin_access(
            actor_role,
            must_change_password=actor_must_change_password,
        )
        return self._tenant_repo.get_platform_overview()


class GetTenantDetailUseCase:
    def __init__(self, tenant_repo: TenantRepository) -> None:
        self._tenant_repo = tenant_repo

    def execute(
        self,
        *,
        actor_role: str,
        tenant_id: UUID,
        actor_must_change_password: bool = False,
    ) -> dict[str, Any]:
        verify_super_admin_access(
            actor_role,
            must_change_password=actor_must_change_password,
        )
        tenant = self._tenant_repo.get_by_id(tenant_id)
        if tenant is None:
            raise NotFoundDomainException("Tenant not found.", code="TENANT_NOT_FOUND")
        return tenant


class ListTenantsUseCase:
    def __init__(self, tenant_repo: TenantRepository) -> None:
        self._tenant_repo = tenant_repo

    def execute(
        self,
        *,
        actor_role: str,
        query: str | None = None,
        is_active: bool | None = None,
        page: int = 1,
        page_size: int = 20,
        actor_must_change_password: bool = False,
    ) -> dict[str, Any]:
        verify_super_admin_access(
            actor_role,
            must_change_password=actor_must_change_password,
        )
        return self._tenant_repo.list_tenants(
            query=query,
            is_active=is_active,
            page=max(1, page),
            page_size=max(1, min(page_size, 100)),
        )


class CreateTenantUseCase:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        tenant_repo: TenantRepository,
        audit_repo: AuditLogRepository,
    ) -> None:
        self._uow_factory = uow_factory
        self._tenant_repo = tenant_repo
        self._audit_repo = audit_repo

    def execute(self, cmd: CreateTenantCommand) -> dict[str, Any]:
        verify_super_admin_access(
            cmd.actor_role,
            must_change_password=cmd.actor_must_change_password,
        )
        effective_name = (cmd.name or "").strip() or (cmd.display_name or "").strip()
        validate_tenant_name(effective_name)
        settings = TenantSettingsEntity(
            display_name=cmd.display_name,
            logo_url=cmd.logo_url,
            primary_color=cmd.primary_color,
            timezone=cmd.timezone,
        )

        if cmd.slug is not None:
            tenant = TenantEntity(name=effective_name, slug=cmd.slug, is_active=True)
            with self._uow_factory():
                if self._tenant_repo.slug_exists(tenant.slug):
                    raise SlugExistsException(tenant.slug)
                return self._persist_tenant(cmd=cmd, tenant=tenant, settings=settings)

        base_slug = normalize_tenant_slug_base(settings.display_name)
        for attempt in range(1, _MAX_AUTO_SLUG_ATTEMPTS + 1):
            candidate_slug = build_suffixed_tenant_slug(base_slug, attempt)
            tenant = TenantEntity(name=effective_name, slug=candidate_slug, is_active=True)
            try:
                with self._uow_factory():
                    if self._tenant_repo.slug_exists(tenant.slug):
                        continue
                    return self._persist_tenant(cmd=cmd, tenant=tenant, settings=settings)
            except SlugExistsException:
                continue

        raise ConflictDomainException(
            "Unable to generate a unique tenant slug after multiple attempts.",
            code="SLUG_GENERATION_CONFLICT",
        )

    def _persist_tenant(
        self,
        *,
        cmd: CreateTenantCommand,
        tenant: TenantEntity,
        settings: TenantSettingsEntity,
    ) -> dict[str, Any]:
        created = self._tenant_repo.create_tenant_with_settings(
            tenant=tenant,
            settings=settings,
        )
        self._audit_repo.record_provisioning_event(
            tenant_id=created["id"],
            actor_id=cmd.actor_id,
            action="TENANT_CREATED",
            ip_address=cmd.ip_address,
            metadata={"slug": tenant.slug, "name": tenant.name},
        )
        return created


class UpdateTenantUseCase:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        tenant_repo: TenantRepository,
        audit_repo: AuditLogRepository,
        auth_gateway: SupabaseAuthGateway,
    ) -> None:
        self._uow_factory = uow_factory
        self._tenant_repo = tenant_repo
        self._audit_repo = audit_repo
        self._auth_gateway = auth_gateway

    def execute(self, cmd: UpdateTenantCommand) -> dict[str, Any]:
        verify_super_admin_access(
            cmd.actor_role,
            must_change_password=cmd.actor_must_change_password,
        )
        has_settings_update = any(
            v is not None
            for v in (cmd.display_name, cmd.logo_url, cmd.primary_color, cmd.timezone)
        )
        has_tenant_update = any(
            v is not None for v in (cmd.name, cmd.slug, cmd.is_active)
        )
        if not has_tenant_update and not has_settings_update:
            raise ValidationDomainException(
                "Provide at least one field to update.",
                code="EMPTY_UPDATE",
            )

        validated_name = validate_tenant_name(cmd.name) if cmd.name is not None else None
        validated_slug = validate_tenant_slug(cmd.slug) if cmd.slug is not None else None

        with self._uow_factory():
            existing = self._tenant_repo.get_by_id(cmd.tenant_id, for_update=True)
            if existing is None:
                raise NotFoundDomainException("Tenant not found.", code="TENANT_NOT_FOUND")

            if validated_slug is not None and validated_slug != existing["slug"]:
                if self._tenant_repo.slug_exists(validated_slug, exclude_tenant_id=cmd.tenant_id):
                    raise SlugExistsException(validated_slug)

            settings_entity: TenantSettingsEntity | None = None
            if has_settings_update:
                current_settings = existing["settings"]
                settings_entity = TenantSettingsEntity(
                    display_name=(
                        cmd.display_name
                        if cmd.display_name is not None
                        else current_settings["display_name"]
                    ),
                    logo_url=(
                        cmd.logo_url
                        if cmd.logo_url is not None
                        else current_settings["logo_url"]
                    ),
                    primary_color=(
                        cmd.primary_color
                        if cmd.primary_color is not None
                        else current_settings["primary_color"]
                    ),
                    timezone=(
                        cmd.timezone
                        if cmd.timezone is not None
                        else current_settings["timezone"]
                    ),
                )

            if has_tenant_update:
                self._tenant_repo.update_tenant(
                    tenant_id=cmd.tenant_id,
                    name=validated_name,
                    slug=validated_slug,
                    is_active=cmd.is_active,
                )

            if settings_entity is not None:
                self._tenant_repo.update_tenant_settings(
                    tenant_id=cmd.tenant_id,
                    settings=settings_entity,
                )

            if cmd.is_active is False:
                user_ids_to_revoke = self._tenant_repo.list_non_super_admin_user_ids(cmd.tenant_id)
                self._auth_gateway.revoke_sessions_for_users(user_ids_to_revoke)

            if cmd.is_active is not None:
                self._audit_repo.record_provisioning_event(
                    tenant_id=cmd.tenant_id,
                    actor_id=cmd.actor_id,
                    action="TENANT_STATUS_TOGGLED",
                    ip_address=cmd.ip_address,
                    metadata={"is_active": cmd.is_active},
                )

            if settings_entity is not None or validated_name is not None or validated_slug is not None:
                metadata: dict[str, Any] = {}
                if validated_name is not None:
                    metadata["name"] = validated_name
                if validated_slug is not None:
                    metadata["slug"] = validated_slug
                if settings_entity is not None:
                    metadata.update(
                        {
                            "display_name": settings_entity.display_name,
                            "primary_color": settings_entity.primary_color,
                            "timezone": settings_entity.timezone,
                        }
                    )
                self._audit_repo.record_provisioning_event(
                    tenant_id=cmd.tenant_id,
                    actor_id=cmd.actor_id,
                    action="TENANT_SETTINGS_UPDATED",
                    ip_address=cmd.ip_address,
                    metadata=metadata,
                )

        return self._tenant_repo.get_by_id(cmd.tenant_id)  # type: ignore[return-value]


class UpdateTenantSettingsUseCase:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        tenant_repo: TenantRepository,
        audit_repo: AuditLogRepository,
    ) -> None:
        self._uow_factory = uow_factory
        self._tenant_repo = tenant_repo
        self._audit_repo = audit_repo

    def execute(self, cmd: UpdateTenantSettingsCommand) -> dict[str, Any]:
        verify_super_admin_access(
            cmd.actor_role,
            must_change_password=cmd.actor_must_change_password,
        )
        settings = TenantSettingsEntity(
            display_name=cmd.display_name,
            logo_url=cmd.logo_url,
            primary_color=cmd.primary_color,
            timezone=cmd.timezone,
        )

        with self._uow_factory():
            existing = self._tenant_repo.get_by_id(cmd.tenant_id, for_update=True)
            if existing is None:
                raise NotFoundDomainException("Tenant not found.", code="TENANT_NOT_FOUND")
            updated = self._tenant_repo.update_tenant_settings(
                tenant_id=cmd.tenant_id,
                settings=settings,
            )
            self._audit_repo.record_provisioning_event(
                tenant_id=cmd.tenant_id,
                actor_id=cmd.actor_id,
                action="TENANT_SETTINGS_UPDATED",
                ip_address=cmd.ip_address,
                metadata={
                    "display_name": settings.display_name,
                    "primary_color": settings.primary_color,
                    "timezone": settings.timezone,
                },
            )
        return updated


class ToggleTenantStatusUseCase:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        tenant_repo: TenantRepository,
        audit_repo: AuditLogRepository,
        auth_gateway: SupabaseAuthGateway,
    ) -> None:
        self._uow_factory = uow_factory
        self._tenant_repo = tenant_repo
        self._audit_repo = audit_repo
        self._auth_gateway = auth_gateway

    def execute(self, cmd: ToggleTenantStatusCommand) -> dict[str, Any]:
        verify_super_admin_access(
            cmd.actor_role,
            must_change_password=cmd.actor_must_change_password,
        )
        user_ids_to_revoke: list[UUID] = []

        with self._uow_factory():
            existing = self._tenant_repo.get_by_id(cmd.tenant_id, for_update=True)
            if existing is None:
                raise NotFoundDomainException("Tenant not found.", code="TENANT_NOT_FOUND")

            updated = self._tenant_repo.set_tenant_active(
                tenant_id=cmd.tenant_id,
                is_active=cmd.is_active,
            )
            if not cmd.is_active:
                user_ids_to_revoke = self._tenant_repo.list_non_super_admin_user_ids(cmd.tenant_id)
                self._auth_gateway.revoke_sessions_for_users(user_ids_to_revoke)

            self._audit_repo.record_provisioning_event(
                tenant_id=cmd.tenant_id,
                actor_id=cmd.actor_id,
                action="TENANT_STATUS_TOGGLED",
                ip_address=cmd.ip_address,
                metadata={"is_active": cmd.is_active},
            )
        return updated


class DeleteTenantCascadeUseCase:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        tenant_repo: TenantRepository,
        auth_gateway: SupabaseAuthGateway,
        orphan_audit_repo: AuthOrphanAuditRepository | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._tenant_repo = tenant_repo
        self._auth_gateway = auth_gateway
        self._orphan_audit_repo = orphan_audit_repo

    def execute(self, cmd: DeleteTenantCommand) -> dict[str, Any]:
        verify_super_admin_access(
            cmd.actor_role,
            must_change_password=cmd.actor_must_change_password,
        )
        deleted_user_ids: list[UUID] = []

        with self._uow_factory():
            existing = self._tenant_repo.get_by_id(cmd.tenant_id, for_update=True)
            if existing is None:
                raise NotFoundDomainException("Tenant not found.", code="TENANT_NOT_FOUND")

            active_orders = self._tenant_repo.count_active_orders(cmd.tenant_id)
            ensure_no_active_orders(active_orders)

            deleted_user_ids = self._tenant_repo.list_non_super_admin_user_ids(cmd.tenant_id)
            self._tenant_repo.delete_tenant_cascade(cmd.tenant_id)

        # Best-effort Supabase Auth cleanup after DB transaction commits.
        orphan_user_ids: list[str] = []
        for user_id in deleted_user_ids:
            try:
                self._auth_gateway.delete_user(user_id)
            except Exception as exc:
                reason = _format_safe_error(exc)
                attempted_at = datetime.now(UTC)
                orphan_user_ids.append(str(user_id))
                logger.warning(
                    "Supabase Auth user cleanup failed after tenant delete: tenant_id=%s auth_user_id=%s error=%s",
                    cmd.tenant_id,
                    user_id,
                    type(exc).__name__,
                )
                if self._orphan_audit_repo is not None:
                    try:
                        self._orphan_audit_repo.record_orphan(
                            auth_user_id=user_id,
                            tenant_id=cmd.tenant_id,
                            operation="TENANT_DELETE_AUTH_CLEANUP",
                            failure_reason=reason,
                            attempted_at=attempted_at,
                        )
                    except Exception as audit_exc:
                        logger.error(
                            "Failed to persist Supabase Auth orphan audit record: "
                            "tenant_id=%s auth_user_id=%s auth_error=%s audit_error=%s",
                            cmd.tenant_id,
                            user_id,
                            type(exc).__name__,
                            type(audit_exc).__name__,
                        )

        return {
            "deleted_user_count": len(deleted_user_ids),
            "orphan_user_ids": orphan_user_ids,
        }


class ListAuthOrphanAuditsUseCase:
    def __init__(self, orphan_audit_repo: AuthOrphanAuditRepository) -> None:
        self._orphan_audit_repo = orphan_audit_repo

    def execute(
        self,
        *,
        actor_role: str,
        tenant_id: UUID | None = None,
        status: str | None = None,
        page: int = 1,
        page_size: int = 25,
        actor_must_change_password: bool = False,
    ) -> dict[str, Any]:
        verify_super_admin_access(
            actor_role,
            must_change_password=actor_must_change_password,
        )
        normalized_status: str | None = None
        if status is not None and status.strip():
            normalized_status = status.strip().upper()
            if normalized_status not in _VALID_ORPHAN_STATUSES:
                raise ValidationDomainException(
                    "Invalid orphan audit status.",
                    code="INVALID_STATUS",
                )
        if page < 1 or page_size < 1 or page_size > 100:
            raise ValidationDomainException(
                "Invalid pagination parameters.",
                code="INVALID_PAGINATION",
            )
        return self._orphan_audit_repo.list_orphans(
            tenant_id=tenant_id,
            status=normalized_status,
            page=page,
            page_size=page_size,
        )


class RetryAuthOrphanCleanupUseCase:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        orphan_audit_repo: AuthOrphanAuditRepository,
        auth_gateway: SupabaseAuthGateway,
    ) -> None:
        self._uow_factory = uow_factory
        self._orphan_audit_repo = orphan_audit_repo
        self._auth_gateway = auth_gateway

    def execute(
        self,
        *,
        actor_role: str,
        orphan_id: UUID,
        actor_must_change_password: bool = False,
    ) -> dict[str, Any]:
        verify_super_admin_access(
            actor_role,
            must_change_password=actor_must_change_password,
        )

        with self._uow_factory():
            orphan = self._orphan_audit_repo.get_for_update(orphan_id)
            if orphan is None:
                raise NotFoundDomainException(
                    "Auth orphan audit record not found.",
                    code="AUTH_ORPHAN_NOT_FOUND",
                )
            if orphan["status"] == "RESOLVED":
                raise ConflictDomainException(
                    "Auth orphan audit record is already resolved.",
                    code="ALREADY_RESOLVED",
                )
            if orphan["status"] == "PENDING":
                raise ConflictDomainException(
                    "Auth orphan cleanup retry is already in progress.",
                    code="RETRY_IN_PROGRESS",
                )
            self._orphan_audit_repo.claim_for_retry(orphan_id)
            auth_user_id = UUID(str(orphan["auth_user_id"]))

        now_utc = datetime.now(UTC)
        try:
            self._auth_gateway.delete_user(auth_user_id)
        except Exception as exc:
            reason = _format_safe_error(exc)
            with self._uow_factory():
                return self._orphan_audit_repo.mark_retry_failed(
                    orphan_id=orphan_id,
                    failure_reason=reason,
                    attempted_at=now_utc,
                )

        with self._uow_factory():
            return self._orphan_audit_repo.mark_resolved(
                orphan_id=orphan_id,
                resolved_at=now_utc,
            )
