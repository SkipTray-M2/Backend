"""Django ORM repository implementations for PRD 5B."""

from __future__ import annotations

from typing import Any
from uuid import UUID
import uuid

from django.db import connection
from django.db.models import Count, Q
from django.utils import timezone

from domain.accounts.policies import SUPER_ADMIN_ROLE, UNI_ADMIN_ROLE
from domain.tenants.entities import (
    ACTIVE_ORDER_STATUSES,
    TenantEntity,
    TenantSettingsEntity,
)
from infrastructure.persistence.models import (
    PublicAdminProvisioningAuditLog,
    PublicCanteen,
    PublicOrder,
    PublicOrderSecurityAuditLog,
    PublicProfile,
    PublicTenant,
    PublicTenantSettings,
)


def _serialize_tenant_row(tenant: PublicTenant, settings: PublicTenantSettings | None, *, canteens_count: int = 0, profiles_count: int = 0) -> dict[str, Any]:
    return {
        "id": tenant.id,
        "name": tenant.name,
        "slug": tenant.slug,
        "is_active": tenant.is_active,
        "created_at": tenant.created_at,
        "updated_at": tenant.updated_at,
        "canteens_count": canteens_count,
        "profiles_count": profiles_count,
        "settings": {
            "display_name": settings.display_name if settings else tenant.name,
            "logo_url": settings.logo_url if settings else "",
            "primary_color": settings.primary_color if settings else "#1B365D",
            "timezone": settings.timezone if settings else "Asia/Kolkata",
        },
    }


def _paginate_queryset(queryset, page: int, page_size: int) -> tuple[int, list[Any]]:
    total = queryset.count()
    offset = (page - 1) * page_size
    items = list(queryset[offset : offset + page_size])
    return total, items


class DjangoTenantRepository:
    def get_platform_metrics(self) -> dict[str, Any]:
        total_tenants = PublicTenant.objects.count()
        active_tenants = PublicTenant.objects.filter(is_active=True).count()
        suspended_tenants = total_tenants - active_tenants
        total_canteens = PublicCanteen.objects.filter(is_active=True).count()
        total_uni_admins = PublicProfile.objects.filter(role=UNI_ADMIN_ROLE).count()
        recent_events = list(
            PublicAdminProvisioningAuditLog.objects.order_by("-created_at")[:10].values(
                "id",
                "tenant_id",
                "actor_id",
                "target_user_id",
                "action",
                "target_role",
                "metadata",
                "created_at",
            )
        )
        return {
            "total_tenants": total_tenants,
            "active_tenants": active_tenants,
            "suspended_tenants": suspended_tenants,
            "total_canteens": total_canteens,
            "total_uni_admins": total_uni_admins,
            "recent_provisioning_events": recent_events,
        }

    def list_tenants(
        self,
        *,
        query: str | None,
        is_active: bool | None,
        page: int,
        page_size: int,
    ) -> dict[str, Any]:
        qs = PublicTenant.objects.select_related("v2_settings").order_by("name")
        if query:
            q = query.strip()
            qs = qs.filter(Q(name__icontains=q) | Q(slug__icontains=q) | Q(v2_settings__display_name__icontains=q))
        if is_active is not None:
            qs = qs.filter(is_active=is_active)

        total, tenants = _paginate_queryset(qs, page, page_size)
        tenant_ids = [t.id for t in tenants]

        canteen_counts = {
            row["tenant_id"]: row["total"]
            for row in PublicCanteen.objects.filter(tenant_id__in=tenant_ids)
            .values("tenant_id")
            .annotate(total=Count("id"))
        }
        profile_counts = {
            row["tenant_id"]: row["total"]
            for row in PublicProfile.objects.filter(tenant_id__in=tenant_ids)
            .values("tenant_id")
            .annotate(total=Count("id"))
        }

        results = []
        for tenant in tenants:
            try:
                settings_obj = tenant.v2_settings
            except PublicTenantSettings.DoesNotExist:
                settings_obj = None
            results.append(
                _serialize_tenant_row(
                    tenant,
                    settings_obj,
                    canteens_count=canteen_counts.get(tenant.id, 0),
                    profiles_count=profile_counts.get(tenant.id, 0),
                )
            )
        return {
            "count": total,
            "page": page,
            "page_size": page_size,
            "results": results,
        }

    def get_by_id(self, tenant_id: UUID, *, for_update: bool = False) -> dict[str, Any] | None:
        qs = PublicTenant.objects.filter(id=tenant_id)
        if for_update and connection.features.has_select_for_update:
            qs = qs.select_for_update()
        else:
            qs = qs.select_related("v2_settings")
        tenant = qs.first()
        if tenant is None:
            return None
        try:
            settings_obj = tenant.v2_settings
        except PublicTenantSettings.DoesNotExist:
            settings_obj = None
        return _serialize_tenant_row(tenant, settings_obj)

    def slug_exists(self, slug: str) -> bool:
        return PublicTenant.objects.filter(slug=slug).exists()

    def create_tenant_with_settings(
        self,
        *,
        tenant: TenantEntity,
        settings: TenantSettingsEntity,
    ) -> dict[str, Any]:
        now = timezone.now()
        tenant_obj = PublicTenant.objects.create(
            id=uuid.uuid4(),
            name=tenant.name,
            slug=tenant.slug,
            is_active=tenant.is_active,
            created_at=now,
            updated_at=now,
        )
        settings_obj = PublicTenantSettings.objects.create(
            id=uuid.uuid4(),
            tenant=tenant_obj,
            display_name=settings.display_name,
            logo_url=settings.logo_url,
            primary_color=settings.primary_color,
            timezone=settings.timezone,
        )
        return _serialize_tenant_row(tenant_obj, settings_obj)

    def update_tenant_settings(
        self,
        *,
        tenant_id: UUID,
        settings: TenantSettingsEntity,
    ) -> dict[str, Any]:
        tenant_obj = PublicTenant.objects.get(id=tenant_id)
        settings_obj, _ = PublicTenantSettings.objects.update_or_create(
            tenant=tenant_obj,
            defaults={
                "display_name": settings.display_name,
                "logo_url": settings.logo_url,
                "primary_color": settings.primary_color,
                "timezone": settings.timezone,
            },
        )
        PublicTenant.objects.filter(id=tenant_id).update(updated_at=timezone.now())
        tenant_obj.refresh_from_db()
        return _serialize_tenant_row(tenant_obj, settings_obj)

    def set_tenant_active(self, *, tenant_id: UUID, is_active: bool) -> dict[str, Any]:
        PublicTenant.objects.filter(id=tenant_id).update(
            is_active=is_active,
            updated_at=timezone.now(),
        )
        return self.get_by_id(tenant_id)  # type: ignore[return-value]

    def count_active_orders(self, tenant_id: UUID) -> int:
        canteen_ids = PublicCanteen.objects.filter(tenant_id=tenant_id).values_list("id", flat=True)
        return PublicOrder.objects.filter(
            canteen_id__in=canteen_ids,
            status__in=ACTIVE_ORDER_STATUSES,
        ).count()

    def list_non_super_admin_user_ids(self, tenant_id: UUID) -> list[UUID]:
        return list(
            PublicProfile.objects.filter(tenant_id=tenant_id)
            .exclude(role=SUPER_ADMIN_ROLE)
            .values_list("id", flat=True)
        )

    def delete_tenant_cascade(self, tenant_id: UUID) -> None:
        """FK-safe teardown across tenant-scoped tables in dependency order."""
        existing_tables = set(connection.introspection.table_names())
        tid = tenant_id.hex if connection.vendor == "sqlite" else str(tenant_id)
        teardown_steps: tuple[tuple[str, str], ...] = (
            ("order_security_audit_log", "DELETE FROM order_security_audit_log WHERE tenant_id = %s"),
            ("order_delay_logs", "DELETE FROM order_delay_logs WHERE tenant_id = %s"),
            (
                "order_collection_overrides",
                "DELETE FROM order_collection_overrides WHERE order_id IN (SELECT id FROM orders WHERE tenant_id = %s)",
            ),
            ("order_otp_challenges", "DELETE FROM order_otp_challenges WHERE tenant_id = %s"),
            (
                "order_items",
                "DELETE FROM order_items WHERE order_id IN (SELECT id FROM orders WHERE tenant_id = %s)",
            ),
            (
                "order_ledger",
                "DELETE FROM order_ledger WHERE order_id IN (SELECT id FROM orders WHERE tenant_id = %s)",
            ),
            (
                "payments",
                "DELETE FROM payments WHERE order_id IN (SELECT id FROM orders WHERE tenant_id = %s)",
            ),
            ("orders", "DELETE FROM orders WHERE tenant_id = %s"),
            (
                "strike_audit",
                "DELETE FROM strike_audit WHERE user_id IN (SELECT id FROM profiles WHERE tenant_id = %s AND role != 'SUPER_ADMIN')",
            ),
            ("user_favorites", "DELETE FROM user_favorites WHERE tenant_id = %s"),
            ("user_devices", "DELETE FROM user_devices WHERE tenant_id = %s"),
            ("inv_transactions", "DELETE FROM inv_transactions WHERE tenant_id = %s"),
            (
                "inv_sales",
                "DELETE FROM inv_sales WHERE canteen_id IN (SELECT id FROM canteens WHERE tenant_id = %s)",
            ),
            (
                "inv_daily_food",
                "DELETE FROM inv_daily_food WHERE canteen_id IN (SELECT id FROM canteens WHERE tenant_id = %s)",
            ),
            (
                "inv_products",
                "DELETE FROM inv_products WHERE canteen_id IN (SELECT id FROM canteens WHERE tenant_id = %s)",
            ),
            (
                "canteen_daily_sequences",
                "DELETE FROM canteen_daily_sequences WHERE canteen_id IN (SELECT id FROM canteens WHERE tenant_id = %s)",
            ),
            ("lunch_slot_configs", "DELETE FROM lunch_slot_configs WHERE tenant_id = %s"),
            ("canteen_tax_configs", "DELETE FROM canteen_tax_configs WHERE tenant_id = %s"),
            ("menu_items", "DELETE FROM menu_items WHERE tenant_id = %s"),
            ("canteens", "DELETE FROM canteens WHERE tenant_id = %s"),
            ("admin_provisioning_audit_log", "DELETE FROM admin_provisioning_audit_log WHERE tenant_id = %s"),
            ("profiles", "DELETE FROM profiles WHERE tenant_id = %s AND role != 'SUPER_ADMIN'"),
            ("tenant_settings", "DELETE FROM tenant_settings WHERE tenant_id = %s"),
            ("tenants", "DELETE FROM tenants WHERE id = %s"),
        )
        with connection.cursor() as cursor:
            for table_name, sql in teardown_steps:
                if table_name in existing_tables:
                    cursor.execute(sql, [tid])


class DjangoAccountRepository:
    def list_uni_admins(
        self,
        *,
        tenant_id: UUID | None,
        page: int,
        page_size: int,
    ) -> dict[str, Any]:
        qs = PublicProfile.objects.filter(role=UNI_ADMIN_ROLE).order_by("name")
        if tenant_id is not None:
            qs = qs.filter(tenant_id=tenant_id)
        total, profiles = _paginate_queryset(qs, page, page_size)

        tenant_ids = {p.tenant_id for p in profiles if p.tenant_id is not None}
        tenants_map = {
            t.id: {"id": t.id, "name": t.name, "slug": t.slug, "is_active": t.is_active}
            for t in PublicTenant.objects.filter(id__in=tenant_ids)
        }

        auth_emails: dict[str, str] = {}
        if connection.vendor == "postgresql" and profiles:
            user_ids = [str(p.id) for p in profiles]
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT id::text, email FROM auth.users WHERE id = ANY(%s::uuid[])",
                    [user_ids],
                )
                auth_emails = {row[0]: row[1] for row in cursor.fetchall()}

        return {
            "count": total,
            "page": page,
            "page_size": page_size,
            "results": [
                {
                    "id": p.id,
                    "name": p.name,
                    "email": auth_emails.get(str(p.id)),
                    "role": p.role,
                    "tenant_id": p.tenant_id,
                    "tenant": tenants_map.get(p.tenant_id),
                    "must_change_password": p.must_change_password,
                }
                for p in profiles
            ],
        }

    def create_uni_admin_profile(
        self,
        *,
        user_id: UUID,
        name: str,
        tenant_id: UUID,
    ) -> dict[str, Any]:
        profile = PublicProfile.objects.create(
            id=user_id,
            name=name,
            role=UNI_ADMIN_ROLE,
            tenant_id=tenant_id,
            canteen_id=None,
            must_change_password=True,
        )
        return {
            "id": profile.id,
            "name": profile.name,
            "role": profile.role,
            "tenant_id": profile.tenant_id,
            "canteen_id": profile.canteen_id,
            "must_change_password": profile.must_change_password,
        }


class DjangoAuditLogRepository:
    def record_provisioning_event(
        self,
        *,
        tenant_id: UUID,
        actor_id: UUID,
        action: str,
        target_user_id: UUID | None = None,
        canteen_id: UUID | None = None,
        target_role: str | None = None,
        ip_address: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        PublicAdminProvisioningAuditLog.objects.create(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            actor_id=actor_id,
            target_user_id=target_user_id,
            canteen_id=canteen_id,
            action=action,
            target_role=target_role,
            ip_address=ip_address,
            metadata=metadata or {},
            created_at=timezone.now(),
        )

    def list_provisioning_logs(
        self,
        *,
        tenant_id: UUID | None,
        action: str | None,
        page: int,
        page_size: int,
    ) -> dict[str, Any]:
        qs = PublicAdminProvisioningAuditLog.objects.order_by("-created_at")
        if tenant_id is not None:
            qs = qs.filter(tenant_id=tenant_id)
        if action:
            qs = qs.filter(action=action.strip())

        total, items = _paginate_queryset(qs, page, page_size)
        return {
            "count": total,
            "page": page,
            "page_size": page_size,
            "results": [
                {
                    "id": item.id,
                    "tenant_id": item.tenant_id,
                    "actor_id": item.actor_id,
                    "target_user_id": item.target_user_id,
                    "canteen_id": item.canteen_id,
                    "action": item.action,
                    "target_role": item.target_role,
                    "ip_address": item.ip_address,
                    "metadata": item.metadata,
                    "created_at": item.created_at,
                }
                for item in items
            ],
        }

    def list_security_logs(
        self,
        *,
        tenant_id: UUID | None,
        canteen_id: UUID | None,
        action_type: str | None,
        page: int,
        page_size: int,
    ) -> dict[str, Any]:
        qs = PublicOrderSecurityAuditLog.objects.order_by("-created_at")
        if tenant_id is not None:
            qs = qs.filter(tenant_id=tenant_id)
        if canteen_id is not None:
            qs = qs.filter(canteen_id=canteen_id)
        if action_type:
            qs = qs.filter(action_type=action_type.strip())

        total, items = _paginate_queryset(qs, page, page_size)
        return {
            "count": total,
            "page": page,
            "page_size": page_size,
            "results": [
                {
                    "id": item.id,
                    "tenant_id": item.tenant_id,
                    "canteen_id": item.canteen_id,
                    "order_id": item.order_id,
                    "actor_id": item.actor_id,
                    "action_type": item.action_type,
                    "attempt_count": item.attempt_count,
                    "ip_address": item.ip_address,
                    "metadata": item.metadata,
                    "created_at": item.created_at,
                }
                for item in items
            ],
        }
