"""Django ORM repository implementations for PRD 5B."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
import logging
from typing import Any
from uuid import UUID
import uuid

from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.models import Count, Q
from django.utils import timezone

from domain.accounts.policies import (
    CANTEEN_ADMIN_ROLE,
    STAFF_ROLE,
    STUDENT_ROLE,
    SUPER_ADMIN_ROLE,
    UNI_ADMIN_ROLE,
)
from domain.canteens.entities import (
    CanteenTaxConfigEntity,
    InventoryProductEntity,
    MenuItemEntity,
    resolve_effective_special,
)
from domain.canteens.scheduling import IST, LunchSlotConfigEntity
from domain.common.exceptions import (
    ConflictDomainException,
    NotFoundDomainException,
    SlugExistsException,
)
from domain.orders.state_machine import HISTORY_ORDER_STATUSES
from domain.tenants.entities import (
    ACTIVE_ORDER_STATUSES,
    TenantEntity,
    TenantSettingsEntity,
)
from domain.tenants.settings_vo import TenantSettingsVO
from infrastructure.persistence.payment_models import (
    PaymentIntentModel as V2PaymentIntentModel,
)
from infrastructure.persistence.models import (
    PublicAdminProvisioningAuditLog,
    PublicAuthOrphanAuditLog,
    PublicCanteen,
    PublicCanteenTaxConfig,
    PublicInvDailyFood,
    PublicInvProduct,
    PublicInvTransaction,
    PublicItemReview,
    PublicLunchSlotConfig,
    PublicMenuItem,
    PublicOrder,
    PublicOrderDelayLog,
    PublicOrderItem,
    PublicOrderOtpChallenge,
    PublicOrderSecurityAuditLog,
    PublicProfile,
    PublicStrikeAudit,
    PublicTenant,
    PublicTenantSettings,
    PublicUserDevice,
    PublicUserFavorite,
    PublicUserNotification,
)


from infrastructure.supabase.client import SupabaseAdminClient

logger = logging.getLogger(__name__)


def _lock_qs(queryset, for_update: bool):
    if for_update and connection.vendor != "sqlite":
        return queryset.select_for_update()
    return queryset


def _lock_qs_skip_locked(queryset, for_update: bool):
    if for_update and connection.vendor != "sqlite":
        return queryset.select_for_update(skip_locked=True)
    return queryset


def _serialize_tenant_row(
    tenant: PublicTenant,
    settings: PublicTenantSettings | None,
    *,
    canteens_count: int = 0,
    active_canteens_count: int = 0,
    profiles_count: int = 0,
) -> dict[str, Any]:
    return {
        "id": tenant.id,
        "name": tenant.name,
        "slug": tenant.slug,
        "is_active": tenant.is_active,
        "created_at": tenant.created_at,
        "updated_at": tenant.updated_at,
        "canteens_count": canteens_count,
        "canteen_count": canteens_count,
        "active_canteen_count": active_canteens_count,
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

    def get_platform_overview(self) -> dict[str, Any]:
        metrics = self.get_platform_metrics()
        return {
            **metrics,
            "total_canteens": PublicCanteen.objects.count(),
            "active_canteens": metrics["total_canteens"],
            "total_users": PublicProfile.objects.count(),
            "total_orders": PublicOrder.objects.count(),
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
        active_canteen_counts = {
            row["tenant_id"]: row["total"]
            for row in PublicCanteen.objects.filter(tenant_id__in=tenant_ids, is_active=True)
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
                    active_canteens_count=active_canteen_counts.get(tenant.id, 0),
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
        canteens_count = PublicCanteen.objects.filter(tenant_id=tenant.id).count()
        profiles_count = PublicProfile.objects.filter(tenant_id=tenant.id).count()
        return _serialize_tenant_row(
            tenant,
            settings_obj,
            canteens_count=canteens_count,
            profiles_count=profiles_count,
        )

    def slug_exists(self, slug: str, *, exclude_tenant_id: UUID | None = None) -> bool:
        qs = PublicTenant.objects.filter(slug=slug)
        if exclude_tenant_id is not None:
            qs = qs.exclude(id=exclude_tenant_id)
        return qs.exists()

    def create_tenant_with_settings(
        self,
        *,
        tenant: TenantEntity,
        settings: TenantSettingsEntity,
    ) -> dict[str, Any]:
        now = timezone.now()
        try:
            tenant_obj = PublicTenant.objects.create(
                id=uuid.uuid4(),
                name=tenant.name,
                slug=tenant.slug,
                is_active=tenant.is_active,
                created_at=now,
                updated_at=now,
            )
        except IntegrityError as exc:
            raise SlugExistsException(tenant.slug) from exc
        settings_obj = PublicTenantSettings.objects.create(
            id=uuid.uuid4(),
            tenant=tenant_obj,
            display_name=settings.display_name,
            logo_url=settings.logo_url,
            primary_color=settings.primary_color,
            timezone=settings.timezone,
        )
        return _serialize_tenant_row(tenant_obj, settings_obj)

    def update_tenant(
        self,
        *,
        tenant_id: UUID,
        name: str | None = None,
        slug: str | None = None,
        is_active: bool | None = None,
    ) -> dict[str, Any]:
        updates: dict[str, Any] = {"updated_at": timezone.now()}
        if name is not None:
            updates["name"] = name
        if slug is not None:
            updates["slug"] = slug
        if is_active is not None:
            updates["is_active"] = is_active
        try:
            PublicTenant.objects.filter(id=tenant_id).update(**updates)
        except IntegrityError as exc:
            if slug is not None:
                raise SlugExistsException(slug) from exc
            raise
        return self.get_by_id(tenant_id)  # type: ignore[return-value]

    def update_tenant_settings(
        self,
        *,
        tenant_id: UUID,
        settings: TenantSettingsEntity | TenantSettingsVO,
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

    def get_by_slug(self, slug: str) -> dict[str, Any] | None:
        tenant = PublicTenant.objects.select_related("v2_settings").filter(slug=slug).first()
        if tenant is None:
            return None
        try:
            settings_obj = tenant.v2_settings
        except PublicTenantSettings.DoesNotExist:
            settings_obj = None
        return _serialize_tenant_row(tenant, settings_obj)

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
            ("item_reviews", "DELETE FROM item_reviews WHERE tenant_id = %s"),
            (
                "user_notifications",
                "DELETE FROM user_notifications WHERE order_id IN (SELECT id FROM orders WHERE tenant_id = %s)",
            ),
            (
                "order_items",
                "DELETE FROM order_items WHERE order_id IN (SELECT id FROM orders WHERE tenant_id = %s)",
            ),
            (
                "order_ledger",
                "DELETE FROM order_ledger WHERE order_id IN (SELECT id FROM orders WHERE tenant_id = %s)",
            ),
            ("orders", "DELETE FROM orders WHERE tenant_id = %s"),
            ("payments", "DELETE FROM payments WHERE tenant_id = %s"),
            ("strike_audit", "DELETE FROM strike_audit WHERE tenant_id = %s"),
            ("user_favorites", "DELETE FROM user_favorites WHERE tenant_id = %s"),
            ("user_devices", "DELETE FROM user_devices WHERE tenant_id = %s"),
            ("menu_items", "DELETE FROM menu_items WHERE tenant_id = %s"),
            ("inv_transactions", "DELETE FROM inv_transactions WHERE tenant_id = %s"),
            ("inv_sale_items", "DELETE FROM inv_sale_items WHERE tenant_id = %s"),
            ("inv_sales", "DELETE FROM inv_sales WHERE tenant_id = %s"),
            ("inv_daily_food", "DELETE FROM inv_daily_food WHERE tenant_id = %s"),
            ("inv_products", "DELETE FROM inv_products WHERE tenant_id = %s"),
            (
                "canteen_daily_sequences",
                "DELETE FROM canteen_daily_sequences WHERE canteen_id IN (SELECT id FROM canteens WHERE tenant_id = %s)",
            ),
            ("lunch_slot_configs", "DELETE FROM lunch_slot_configs WHERE tenant_id = %s"),
            ("canteen_tax_configs", "DELETE FROM canteen_tax_configs WHERE tenant_id = %s"),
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


def _fetch_auth_emails(user_ids: list[str]) -> dict[str, str]:
    """Resolve user email addresses from Supabase auth.users, falling back to Admin API on DB errors."""
    if connection.vendor != "postgresql" or not user_ids:
        return {}
    str_ids = [str(uid) for uid in user_ids if uid]
    if not str_ids:
        return {}
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT id::text, email FROM auth.users WHERE id::text = ANY(%s)",
                [str_ids],
            )
            return {row[0]: row[1] for row in cursor.fetchall()}
    except (DatabaseError, Exception) as exc:
        logger.warning(
            "Direct auth.users email lookup failed (%s); falling back to Supabase Admin API.",
            type(exc).__name__,
        )
        try:
            return SupabaseAdminClient().fetch_emails_by_ids(str_ids)
        except Exception as fallback_exc:
            logger.warning(
                "Supabase Admin email fallback failed (%s); returning empty map.",
                type(fallback_exc).__name__,
            )
            return {}


def _find_auth_user_ids_by_email(query: str) -> list[UUID]:
    """Resolve matching auth.users IDs for email search on PostgreSQL backends."""
    if connection.vendor != "postgresql" or not query:
        return []
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT id FROM auth.users WHERE email ILIKE %s",
            [f"%{query}%"],
        )
        return [row[0] for row in cursor.fetchall()]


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
        auth_emails = _fetch_auth_emails([str(p.id) for p in profiles])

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

    def list_canteen_admins(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID | None,
        page: int,
        page_size: int,
    ) -> dict[str, Any]:
        qs = PublicProfile.objects.filter(
            tenant_id=tenant_id,
            role=CANTEEN_ADMIN_ROLE,
        ).order_by("name")
        if canteen_id is not None:
            qs = qs.filter(canteen_id=canteen_id)
        total, profiles = _paginate_queryset(qs, page, page_size)

        canteen_ids = {p.canteen_id for p in profiles if p.canteen_id is not None}
        canteens_map = {
            c.id: {"id": c.id, "name": c.name, "code": c.code, "is_active": c.is_active}
            for c in PublicCanteen.objects.filter(id__in=canteen_ids)
        }
        auth_emails = _fetch_auth_emails([str(p.id) for p in profiles])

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
                    "canteen_id": p.canteen_id,
                    "canteen": canteens_map.get(p.canteen_id),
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

    def create_canteen_admin_profile(
        self,
        *,
        user_id: UUID,
        name: str,
        tenant_id: UUID,
        canteen_id: UUID,
    ) -> dict[str, Any]:
        profile = PublicProfile.objects.create(
            id=user_id,
            name=name,
            role=CANTEEN_ADMIN_ROLE,
            tenant_id=tenant_id,
            canteen_id=canteen_id,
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

    def get_profile(self, user_id: UUID, *, for_update: bool = False) -> dict[str, Any] | None:
        qs = _lock_qs(PublicProfile.objects.filter(id=user_id), for_update)
        p = qs.first()
        if p is None:
            return None
        return {
            "id": p.id,
            "name": p.name,
            "id_number": p.id_number,
            "phone_number": p.phone_number,
            "role": p.role,
            "strike_count": p.strike_count,
            "suspended_until": p.suspended_until,
            "tenant_id": p.tenant_id,
            "canteen_id": p.canteen_id,
            "must_change_password": p.must_change_password,
            "guest_expires_at": p.guest_expires_at,
        }

    def update_profile_strikes(
        self,
        *,
        user_id: UUID,
        strike_count: int,
        suspended_until: datetime | None,
    ) -> dict[str, Any]:
        PublicProfile.objects.filter(id=user_id).update(
            strike_count=strike_count,
            suspended_until=suspended_until,
        )
        return self.get_profile(user_id)  # type: ignore[return-value]

    def record_strike_audit(
        self,
        *,
        tenant_id: UUID,
        actor_id: UUID,
        student_id: UUID,
        order_id: UUID,
        action: str,
        strikes_before: int,
        strikes_after: int,
        suspended_until_after: datetime | None,
    ) -> None:
        PublicStrikeAudit.objects.create(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            actor_id=actor_id,
            student_id=student_id,
            order_id=order_id,
            action=action,
            strikes_before=strikes_before,
            strikes_after=strikes_after,
            suspended_until_after=suspended_until_after,
            created_at=timezone.now(),
        )

    def list_canteen_staff(self, *, tenant_id: UUID, canteen_id: UUID) -> list[dict[str, Any]]:
        profiles = list(
            PublicProfile.objects.filter(
                tenant_id=tenant_id,
                canteen_id=canteen_id,
                role=STAFF_ROLE,
            ).order_by("name")
        )
        auth_emails = _fetch_auth_emails([str(p.id) for p in profiles])
        return [
            {
                "id": p.id,
                "name": p.name,
                "email": auth_emails.get(str(p.id)),
                "id_number": p.id_number,
                "role": p.role,
                "tenant_id": p.tenant_id,
                "canteen_id": p.canteen_id,
                "must_change_password": p.must_change_password,
            }
            for p in profiles
        ]

    def create_staff_profile(
        self,
        *,
        user_id: UUID,
        name: str,
        id_number: str | None,
        tenant_id: UUID,
        canteen_id: UUID,
    ) -> dict[str, Any]:
        profile = PublicProfile.objects.create(
            id=user_id,
            name=name,
            id_number=id_number,
            role=STAFF_ROLE,
            tenant_id=tenant_id,
            canteen_id=canteen_id,
            must_change_password=True,
        )
        return {
            "id": profile.id,
            "name": profile.name,
            "id_number": profile.id_number,
            "role": profile.role,
            "tenant_id": profile.tenant_id,
            "canteen_id": profile.canteen_id,
            "must_change_password": profile.must_change_password,
        }

    def list_student_id_numbers(self, *, tenant_id: UUID) -> set[str]:
        rows = (
            PublicProfile.objects.filter(tenant_id=tenant_id, role=STUDENT_ROLE)
            .exclude(id_number__isnull=True)
            .exclude(id_number="")
            .values_list("id_number", flat=True)
        )
        return {str(val).strip().lower() for val in rows if val and str(val).strip()}

    def create_student_profile(
        self,
        *,
        user_id: UUID,
        name: str,
        tenant_id: UUID,
        id_number: str | None = None,
        department: str | None = None,
        phone_number: str | None = None,
    ) -> dict[str, Any]:
        profile = PublicProfile.objects.create(
            id=user_id,
            name=name,
            id_number=id_number,
            department=department,
            phone_number=phone_number,
            role=STUDENT_ROLE,
            tenant_id=tenant_id,
            canteen_id=None,
            must_change_password=True,
        )
        return {
            "id": profile.id,
            "name": profile.name,
            "id_number": profile.id_number,
            "department": profile.department,
            "phone_number": profile.phone_number,
            "role": profile.role,
            "tenant_id": profile.tenant_id,
            "canteen_id": profile.canteen_id,
            "must_change_password": profile.must_change_password,
            "guest_expires_at": profile.guest_expires_at,
        }

    def create_tenant_user_profile(
        self,
        *,
        user_id: UUID,
        name: str,
        role: str,
        tenant_id: UUID,
        guest_expires_at: datetime | None = None,
        id_number: str | None = None,
        department: str | None = None,
        phone_number: str | None = None,
    ) -> dict[str, Any]:
        profile = PublicProfile.objects.create(
            id=user_id,
            name=name,
            id_number=id_number,
            department=department,
            phone_number=phone_number,
            role=role,
            tenant_id=tenant_id,
            canteen_id=None,
            must_change_password=True,
            guest_expires_at=guest_expires_at,
        )
        return {
            "id": profile.id,
            "name": profile.name,
            "id_number": profile.id_number,
            "department": profile.department,
            "phone_number": profile.phone_number,
            "role": profile.role,
            "tenant_id": profile.tenant_id,
            "canteen_id": profile.canteen_id,
            "must_change_password": profile.must_change_password,
            "guest_expires_at": profile.guest_expires_at,
        }

    def list_tenant_users(
        self,
        *,
        tenant_id: UUID,
        role: str | None = None,
        query: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> dict[str, Any]:
        qs = PublicProfile.objects.filter(tenant_id=tenant_id).exclude(role=SUPER_ADMIN_ROLE)
        if role:
            qs = qs.filter(role=role.strip().upper())
        if query and query.strip():
            q = query.strip()
            email_ids = _find_auth_user_ids_by_email(q)
            text_filter = Q(name__icontains=q) | Q(id_number__icontains=q)
            if email_ids:
                text_filter = text_filter | Q(id__in=email_ids)
            qs = qs.filter(text_filter)
        qs = qs.order_by("name", "id")

        total, profiles = _paginate_queryset(qs, page, page_size)
        auth_emails = _fetch_auth_emails([str(p.id) for p in profiles])

        return {
            "count": total,
            "page": page,
            "page_size": page_size,
            "results": [
                {
                    "id": p.id,
                    "username": p.id_number,
                    "name": p.name,
                    "email": auth_emails.get(str(p.id)),
                    "id_number": p.id_number,
                    "department": p.department,
                    "phone_number": p.phone_number,
                    "role": p.role,
                    "tenant_id": p.tenant_id,
                    "canteen_id": p.canteen_id,
                    "must_change_password": p.must_change_password,
                    "guest_expires_at": p.guest_expires_at,
                }
                for p in profiles
            ],
        }

    def complete_password_setup(self, *, user_id: UUID) -> None:
        PublicProfile.objects.filter(id=user_id).update(must_change_password=False)

    def update_profile_phone_number(
        self,
        *,
        user_id: UUID,
        phone_number: str | None,
    ) -> dict[str, Any]:
        PublicProfile.objects.filter(id=user_id).update(phone_number=phone_number)
        return self.get_profile(user_id)  # type: ignore[return-value]

    def list_student_strikes(
        self,
        *,
        tenant_id: UUID,
        query: str | None,
        suspended_only: bool,
        page: int,
        page_size: int,
    ) -> dict[str, Any]:
        qs = PublicProfile.objects.filter(
            tenant_id=tenant_id,
            role__in=("STUDENT", "TEACHER"),
        ).order_by("-strike_count", "name")
        if query:
            q = query.strip()
            qs = qs.filter(Q(name__icontains=q) | Q(id_number__icontains=q))
        if suspended_only:
            qs = qs.filter(suspended_until__gt=timezone.now())

        total, profiles = _paginate_queryset(qs, page, page_size)
        profile_ids = [p.id for p in profiles]
        auth_emails = _fetch_auth_emails([str(pid) for pid in profile_ids])
        last_strike_by_student: dict[UUID, datetime] = {}
        if profile_ids and "strike_audit" in set(connection.introspection.table_names()):
            for audit in (
                PublicStrikeAudit.objects.filter(
                    tenant_id=tenant_id,
                    student_id__in=profile_ids,
                )
                .order_by("-created_at")
            ):
                if audit.student_id not in last_strike_by_student:
                    last_strike_by_student[audit.student_id] = audit.created_at

        return {
            "count": total,
            "page": page,
            "page_size": page_size,
            "results": [
                {
                    "id": p.id,
                    "user_id": p.id,
                    "name": p.name,
                    "id_number": p.id_number,
                    "email": auth_emails.get(str(p.id), ""),
                    "role": p.role,
                    "strike_count": p.strike_count,
                    "suspended_until": p.suspended_until,
                    "last_strike_at": last_strike_by_student.get(p.id),
                    "last_strike_reason": None,
                }
                for p in profiles
            ],
        }

    def get_profile_for_update(self, user_id: UUID) -> dict[str, Any] | None:
        profile = PublicProfile.objects.select_for_update().filter(id=user_id).first()
        if profile is None:
            return None
        return {
            "id": profile.id,
            "name": profile.name,
            "role": profile.role,
            "tenant_id": profile.tenant_id,
            "canteen_id": profile.canteen_id,
            "strike_count": profile.strike_count,
            "suspended_until": profile.suspended_until,
            "must_change_password": profile.must_change_password,
            "guest_expires_at": profile.guest_expires_at,
        }

    def reset_student_strikes(self, *, user_id: UUID) -> None:
        PublicProfile.objects.filter(id=user_id).update(
            strike_count=0,
            suspended_until=None,
        )

    def upsert_device_token(
        self,
        *,
        tenant_id: UUID,
        user_id: UUID,
        push_token: str,
        platform: str,
    ) -> dict[str, Any]:
        obj, _ = PublicUserDevice.objects.update_or_create(
            user_id=user_id,
            push_token=push_token,
            defaults={
                "tenant_id": tenant_id,
                "platform": platform,
                "updated_at": timezone.now(),
            },
        )
        return {
            "id": obj.id,
            "user_id": obj.user_id,
            "push_token": obj.push_token,
            "platform": obj.platform,
        }


def _serialize_canteen(c: PublicCanteen) -> dict[str, Any]:
    return {
        "id": c.id,
        "tenant_id": c.tenant_id,
        "name": c.name,
        "code": c.code,
        "is_active": c.is_active,
    }


class DjangoCanteenRepository:
    def list_by_tenant(self, tenant_id: UUID) -> list[dict[str, Any]]:
        canteens = list(PublicCanteen.objects.filter(tenant_id=tenant_id).order_by("name"))
        if not canteens:
            return []

        canteen_ids = [c.id for c in canteens]
        existing_tables = set(connection.introspection.table_names())

        active_orders_by_canteen: dict[UUID, int] = {}
        if "orders" in existing_tables:
            for row in (
                PublicOrder.objects.filter(
                    canteen_id__in=canteen_ids,
                    status__in=ACTIVE_ORDER_STATUSES,
                )
                .values("canteen_id")
                .annotate(total=Count("id"))
            ):
                active_orders_by_canteen[row["canteen_id"]] = row["total"]

        admins_by_canteen: dict[UUID, dict[str, Any]] = {}
        admin_profiles = list(
            PublicProfile.objects.filter(
                tenant_id=tenant_id,
                role=CANTEEN_ADMIN_ROLE,
                canteen_id__in=canteen_ids,
            ).order_by("name")
        )
        admin_emails = _fetch_auth_emails([str(p.id) for p in admin_profiles])
        for p in admin_profiles:
            if p.canteen_id and p.canteen_id not in admins_by_canteen:
                admins_by_canteen[p.canteen_id] = {
                    "id": p.id,
                    "name": p.name,
                    "email": admin_emails.get(str(p.id), ""),
                }

        created_at_by_canteen: dict[str, Any] = {}
        with connection.cursor() as cursor:
            canteen_cols = {
                col.name
                for col in connection.introspection.get_table_description(cursor, "canteens")
            }
            if "created_at" in canteen_cols:
                tid = tenant_id.hex if connection.vendor == "sqlite" else str(tenant_id)
                cursor.execute("SELECT id, created_at FROM canteens WHERE tenant_id = %s", [tid])
                for cid, created_val in cursor.fetchall():
                    created_at_by_canteen[str(cid)] = created_val

        return [
            {
                **_serialize_canteen(c),
                "assigned_canteen_admin": admins_by_canteen.get(c.id),
                "active_orders_count": active_orders_by_canteen.get(c.id, 0),
                "created_at": created_at_by_canteen.get(str(c.id))
                or created_at_by_canteen.get(c.id.hex),
            }
            for c in canteens
        ]

    def get_by_id(self, canteen_id: UUID, *, for_update: bool = False) -> dict[str, Any] | None:
        qs = _lock_qs(PublicCanteen.objects, for_update)
        c = qs.filter(id=canteen_id).first()
        return _serialize_canteen(c) if c is not None else None

    def name_exists(
        self,
        *,
        tenant_id: UUID,
        name: str,
        exclude_canteen_id: UUID | None = None,
    ) -> bool:
        qs = PublicCanteen.objects.filter(tenant_id=tenant_id, name__iexact=name)
        if exclude_canteen_id is not None:
            qs = qs.exclude(id=exclude_canteen_id)
        return qs.exists()

    def update_canteen(
        self,
        *,
        canteen_id: UUID,
        name: str | None = None,
        code: str | None = None,
        is_active: bool | None = None,
    ) -> dict[str, Any]:
        updates: dict[str, Any] = {}
        if name is not None:
            updates["name"] = name
        if code is not None:
            updates["code"] = code or None
        if is_active is not None:
            updates["is_active"] = is_active
        if updates:
            PublicCanteen.objects.filter(id=canteen_id).update(**updates)
        canteen = PublicCanteen.objects.get(id=canteen_id)
        enriched = [
            item
            for item in self.list_by_tenant(canteen.tenant_id)
            if str(item["id"]) == str(canteen_id)
        ]
        return enriched[0] if enriched else _serialize_canteen(canteen)

    def create_canteen_with_defaults(
        self,
        *,
        tenant_id: UUID,
        name: str,
        code: str | None = None,
    ) -> dict[str, Any]:
        canteen = PublicCanteen.objects.create(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            name=name,
            code=code,
            is_active=True,
        )
        PublicLunchSlotConfig.objects.create(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            canteen_id=canteen.id,
            slot_mode="FIXED",
            max_items_per_order=5,
        )
        PublicCanteenTaxConfig.objects.create(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            canteen_id=canteen.id,
            gst_rate_percent=5,
            gstin="",
            is_tax_inclusive=True,
        )
        return _serialize_canteen(canteen)

    def count_active_orders(self, canteen_id: UUID) -> int:
        return PublicOrder.objects.filter(
            canteen_id=canteen_id,
            status__in=ACTIVE_ORDER_STATUSES,
        ).count()

    def list_canteen_user_ids(self, canteen_id: UUID) -> list[UUID]:
        return list(
            PublicProfile.objects.filter(
                canteen_id=canteen_id,
                role__in=[CANTEEN_ADMIN_ROLE, STAFF_ROLE],
            ).values_list("id", flat=True)
        )

    def delete_canteen(self, canteen_id: UUID) -> None:
        """FK-safe teardown across canteen-scoped tables and associated admin/staff accounts."""
        existing_tables = set(connection.introspection.table_names())
        cid = canteen_id.hex if connection.vendor == "sqlite" else str(canteen_id)
        teardown_steps: tuple[tuple[str, str], ...] = (
            ("order_security_audit_log", "DELETE FROM order_security_audit_log WHERE canteen_id = %s"),
            ("order_delay_logs", "DELETE FROM order_delay_logs WHERE canteen_id = %s"),
            (
                "order_collection_overrides",
                "DELETE FROM order_collection_overrides WHERE order_id IN (SELECT id FROM orders WHERE canteen_id = %s)",
            ),
            ("order_otp_challenges", "DELETE FROM order_otp_challenges WHERE canteen_id = %s"),
            (
                "item_reviews",
                "DELETE FROM item_reviews WHERE order_id IN (SELECT id FROM orders WHERE canteen_id = %s)",
            ),
            (
                "user_notifications",
                "DELETE FROM user_notifications WHERE order_id IN (SELECT id FROM orders WHERE canteen_id = %s)",
            ),
            (
                "order_items",
                "DELETE FROM order_items WHERE order_id IN (SELECT id FROM orders WHERE canteen_id = %s)",
            ),
            (
                "order_ledger",
                "DELETE FROM order_ledger WHERE order_id IN (SELECT id FROM orders WHERE canteen_id = %s)",
            ),
            ("orders", "DELETE FROM orders WHERE canteen_id = %s"),
            ("user_favorites", "DELETE FROM user_favorites WHERE canteen_id = %s"),
            (
                "user_favorites",
                "DELETE FROM user_favorites WHERE user_id IN (SELECT id FROM profiles WHERE canteen_id = %s AND role IN ('CANTEEN_ADMIN', 'STAFF'))",
            ),
            ("menu_items", "DELETE FROM menu_items WHERE canteen_id = %s"),
            ("inv_transactions", "DELETE FROM inv_transactions WHERE canteen_id = %s"),
            (
                "inv_sale_items",
                "DELETE FROM inv_sale_items WHERE sale_id IN (SELECT id FROM inv_sales WHERE canteen_id = %s)",
            ),
            ("inv_sales", "DELETE FROM inv_sales WHERE canteen_id = %s"),
            ("inv_daily_food", "DELETE FROM inv_daily_food WHERE canteen_id = %s"),
            ("inv_products", "DELETE FROM inv_products WHERE canteen_id = %s"),
            ("canteen_daily_sequences", "DELETE FROM canteen_daily_sequences WHERE canteen_id = %s"),
            ("lunch_slot_configs", "DELETE FROM lunch_slot_configs WHERE canteen_id = %s"),
            ("canteen_tax_configs", "DELETE FROM canteen_tax_configs WHERE canteen_id = %s"),
            (
                "admin_provisioning_audit_log",
                "UPDATE admin_provisioning_audit_log SET actor_id = NULL "
                "WHERE actor_id IN (SELECT id FROM profiles WHERE canteen_id = %s AND role IN ('CANTEEN_ADMIN', 'STAFF'))",
            ),
            (
                "admin_provisioning_audit_log",
                "UPDATE admin_provisioning_audit_log SET target_user_id = NULL "
                "WHERE target_user_id IN (SELECT id FROM profiles WHERE canteen_id = %s AND role IN ('CANTEEN_ADMIN', 'STAFF'))",
            ),
            (
                "admin_provisioning_audit_log",
                "UPDATE admin_provisioning_audit_log SET canteen_id = NULL WHERE canteen_id = %s",
            ),
            (
                "user_devices",
                "DELETE FROM user_devices WHERE user_id IN (SELECT id FROM profiles WHERE canteen_id = %s AND role IN ('CANTEEN_ADMIN', 'STAFF'))",
            ),
            (
                "profiles",
                "DELETE FROM profiles WHERE canteen_id = %s AND role IN ('CANTEEN_ADMIN', 'STAFF')",
            ),
            ("profiles", "UPDATE profiles SET canteen_id = NULL WHERE canteen_id = %s"),
            ("canteens", "DELETE FROM canteens WHERE id = %s"),
        )
        with connection.cursor() as cursor:
            for table_name, sql in teardown_steps:
                if table_name in existing_tables:
                    cursor.execute(sql, [cid])

    def get_canteen(self, canteen_id: UUID, *, tenant_id: UUID | None = None) -> dict[str, Any] | None:
        qs = PublicCanteen.objects.filter(id=canteen_id)
        if tenant_id is not None:
            qs = qs.filter(tenant_id=tenant_id)
        c = qs.first()
        return _serialize_canteen(c) if c is not None else None

    def get_lunch_slot_config(self, canteen_id: UUID, *, for_update: bool = False) -> dict[str, Any] | None:
        qs = _lock_qs(PublicLunchSlotConfig.objects.filter(canteen_id=canteen_id), for_update)
        obj = qs.first()
        return _serialize_lunch_config(obj) if obj else None

    def upsert_lunch_slot_config(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        config: LunchSlotConfigEntity,
    ) -> dict[str, Any]:
        obj, _ = PublicLunchSlotConfig.objects.update_or_create(
            canteen_id=canteen_id,
            defaults={
                "tenant_id": tenant_id,
                "is_lunch_enabled": config.is_lunch_enabled,
                "is_sunday_closed": config.is_sunday_closed,
                "slot_mode": config.slot_mode,
                "service_start_time": config.service_start_time,
                "service_end_time": config.service_end_time,
                "slot_duration_minutes": config.slot_duration_minutes,
                "custom_slots": list(config.custom_slots),
                "disabled_slots": list(config.disabled_slots),
                "slot_capacities": dict(config.slot_capacities),
                "default_slot_capacity": config.default_slot_capacity,
                "max_concurrent_orders": config.max_concurrent_orders,
                "min_notice_minutes": config.min_notice_minutes,
                "order_cutoff_minutes": config.order_cutoff_minutes,
                "kitchen_parallelism": config.kitchen_parallelism,
                "max_items_per_order": config.max_items_per_order,
                "updated_at": timezone.now(),
            },
        )
        return _serialize_lunch_config(obj)

    def get_tax_config(self, canteen_id: UUID) -> dict[str, Any] | None:
        obj = PublicCanteenTaxConfig.objects.filter(canteen_id=canteen_id).first()
        if obj is None:
            return None
        return {
            "id": obj.id,
            "tenant_id": obj.tenant_id,
            "canteen_id": obj.canteen_id,
            "gst_rate_percent": str(obj.gst_rate_percent),
            "is_tax_inclusive": obj.is_tax_inclusive,
            "gstin": obj.gstin,
        }

    def upsert_tax_config(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        config: CanteenTaxConfigEntity,
    ) -> dict[str, Any]:
        obj, _ = PublicCanteenTaxConfig.objects.update_or_create(
            canteen_id=canteen_id,
            defaults={
                "tenant_id": tenant_id,
                "gst_rate_percent": config.gst_rate_percent,
                "is_tax_inclusive": config.is_tax_inclusive,
                "gstin": config.gstin,
                "updated_at": timezone.now(),
            },
        )
        return {
            "id": obj.id,
            "tenant_id": obj.tenant_id,
            "canteen_id": obj.canteen_id,
            "gst_rate_percent": str(obj.gst_rate_percent),
            "is_tax_inclusive": obj.is_tax_inclusive,
            "gstin": obj.gstin,
        }

    def get_slot_order_counts(self, canteen_id: UUID, target_date: date) -> dict[str, int]:
        start_ist = datetime.combine(target_date, datetime.min.time(), tzinfo=IST)
        end_ist = datetime.combine(target_date, datetime.max.time(), tzinfo=IST)
        rows = (
            PublicOrder.objects.filter(
                canteen_id=canteen_id,
                created_at__gte=start_ist,
                created_at__lte=end_ist,
            )
            .exclude(status__in=("CANCELLED", "REJECTED"))
            .values("pickup_time")
            .annotate(total=Count("id"))
        )
        return {row["pickup_time"]: int(row["total"]) for row in rows}

    def count_concurrent_active_orders(self, canteen_id: UUID) -> int:
        return PublicOrder.objects.filter(
            canteen_id=canteen_id,
            status__in=ACTIVE_ORDER_STATUSES,
        ).count()

    def list_active_orders_for_canteen(self, canteen_id: UUID) -> list[dict[str, Any]]:
        orders = PublicOrder.objects.filter(
            canteen_id=canteen_id,
            status__in=ACTIVE_ORDER_STATUSES,
        ).order_by("created_at")
        return [
            {
                "id": o.id,
                "status": o.status,
                "prep_time_minutes": o.estimated_prep_duration_minutes,
                "accepted_at": o.accepted_at,
                "target_ready_by_time": o.target_ready_by_time,
                "created_at": o.created_at,
            }
            for o in orders
        ]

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

    def record_strike_audit(
        self,
        *,
        tenant_id: UUID,
        student_id: UUID,
        actor_id: UUID,
        action: str,
        previous_strikes: int,
        new_strikes: int,
        reason: str,
    ) -> None:
        PublicStrikeAudit.objects.create(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            student_id=student_id,
            actor_id=actor_id,
            action=action,
            strikes_before=previous_strikes,
            strikes_after=new_strikes,
            suspended_until_after=None,
            created_at=timezone.now(),
        )

    def list_strike_logs(
        self,
        *,
        tenant_id: UUID | None,
        student_id: UUID | None,
        page: int,
        page_size: int,
        query: str | None = None,
        action: str | None = None,
    ) -> dict[str, Any]:
        qs = PublicStrikeAudit.objects.order_by("-created_at")
        if tenant_id is not None:
            qs = qs.filter(tenant_id=tenant_id)
        if student_id is not None:
            qs = qs.filter(student_id=student_id)
        if action:
            cleaned_action = action.strip()
            if cleaned_action == "STRIKE_ADDED":
                qs = qs.filter(action__in=("NO_SHOW_STRIKE", "STRIKE_ADDED"))
            else:
                qs = qs.filter(action=cleaned_action)
        if query:
            q_val = query.strip()
            matching_student_ids = list(
                PublicProfile.objects.filter(
                    Q(name__icontains=q_val) | Q(id_number__icontains=q_val)
                ).values_list("id", flat=True)
            )
            qs = qs.filter(student_id__in=matching_student_ids)

        total, items = _paginate_queryset(qs, page, page_size)
        profile_ids = {item.student_id for item in items} | {
            item.actor_id for item in items if item.actor_id is not None
        }
        profiles_map = {
            p.id: p for p in PublicProfile.objects.filter(id__in=profile_ids)
        }

        results = []
        for item in items:
            student = profiles_map.get(item.student_id)
            actor = profiles_map.get(item.actor_id)
            before = item.strikes_before or 0
            after = item.strikes_after or 0
            delta = after - before
            reason = (
                "No-show strike applied"
                if item.action in ("NO_SHOW_STRIKE", "STRIKE_ADDED")
                else "Strikes reset by admin"
            )
            results.append(
                {
                    "id": item.id,
                    "tenant_id": item.tenant_id,
                    "user_id": item.student_id,
                    "student_id": item.student_id,
                    "user_name": student.name if student else str(item.student_id),
                    "id_number": (student.id_number or "") if student else "",
                    "actor_id": item.actor_id,
                    "actor_name": actor.name if actor else None,
                    "order_id": item.order_id,
                    "action": item.action,
                    "delta": delta,
                    "previous_strikes": item.strikes_before,
                    "new_strikes": item.strikes_after,
                    "strikes_after": item.strikes_after,
                    "reason": reason,
                    "suspended_until_after": item.suspended_until_after,
                    "created_at": item.created_at,
                }
            )

        return {
            "count": total,
            "page": page,
            "page_size": page_size,
            "results": results,
        }

    def record_security_event(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        order_id: UUID,
        actor_id: UUID,
        action_type: str,
        attempt_count: int = 0,
        ip_address: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        PublicOrderSecurityAuditLog.objects.create(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            canteen_id=canteen_id,
            order_id=order_id,
            actor_id=actor_id,
            action_type=action_type,
            attempt_count=attempt_count,
            ip_address=ip_address,
            metadata=metadata or {},
            created_at=timezone.now(),
        )


def _serialize_lunch_config(obj: PublicLunchSlotConfig) -> dict[str, Any]:
    return {
        "id": obj.id,
        "tenant_id": obj.tenant_id,
        "canteen_id": obj.canteen_id,
        "is_lunch_enabled": obj.is_lunch_enabled,
        "is_sunday_closed": obj.is_sunday_closed,
        "slot_mode": obj.slot_mode,
        "service_start_time": obj.service_start_time,
        "service_end_time": obj.service_end_time,
        "slot_duration_minutes": obj.slot_duration_minutes,
        "custom_slots": list(obj.custom_slots or []),
        "disabled_slots": list(obj.disabled_slots or []),
        "slot_capacities": dict(obj.slot_capacities or {}),
        "default_slot_capacity": obj.default_slot_capacity,
        "default_prep_time_minutes": obj.default_prep_time_minutes,
        "max_concurrent_orders": obj.max_concurrent_orders,
        "min_notice_minutes": obj.min_notice_minutes,
        "order_cutoff_minutes": obj.order_cutoff_minutes,
        "kitchen_parallelism": obj.kitchen_parallelism,
        "max_items_per_order": obj.max_items_per_order,
    }


def _serialize_menu_item(obj: PublicMenuItem) -> dict[str, Any]:
    effective_is_special, effective_tag = resolve_effective_special(
        is_special=bool(obj.is_special),
        special_tag=obj.special_tag,
        special_expires_at=obj.special_expires_at,
        now_utc=timezone.now(),
    )
    return {
        "id": obj.id,
        "tenant_id": obj.tenant_id,
        "canteen_id": obj.canteen_id,
        "name": obj.name,
        "short_description": obj.short_description,
        "price": str(obj.price),
        "veg_non_veg": obj.veg_non_veg,
        "category": obj.category,
        "prep_time_minutes": obj.prep_time_minutes,
        "gst_rate_percent": str(obj.gst_rate_percent) if obj.gst_rate_percent is not None else None,
        "hsn_code": obj.hsn_code,
        "is_special": effective_is_special,
        "special_tag": effective_tag,
        "special_expires_at": obj.special_expires_at,
        "inv_product_id": obj.inv_product_id,
        "is_sold_out": obj.is_sold_out,
    }


def _serialize_inv_product(obj: PublicInvProduct) -> dict[str, Any]:
    return {
        "id": obj.id,
        "tenant_id": obj.tenant_id,
        "canteen_id": obj.canteen_id,
        "product_name": obj.product_name,
        "category": obj.category,
        "product_type": obj.product_type,
        "sku": obj.sku,
        "purchase_price": str(obj.purchase_price) if obj.purchase_price is not None else None,
        "selling_price": str(obj.selling_price),
        "current_stock": int(obj.current_stock),
        "min_stock": int(obj.min_stock),
    }


def fetch_orders_payment_details(
    order_ids: list[UUID],
) -> dict[UUID, tuple[str | None, str | None]]:
    """Batch-fetch (payment_status, transaction_reference_number) for orders without N+1 queries."""
    if not order_ids:
        return {}

    result: dict[UUID, tuple[str | None, str | None]] = {oid: (None, None) for oid in order_ids}
    existing_tables = set(connection.introspection.table_names())
    if "orders" not in existing_tables:
        return result

    is_sqlite = connection.vendor == "sqlite"
    db_order_ids = [oid.hex if is_sqlite else str(oid) for oid in order_ids]
    placeholders = ", ".join(["%s"] * len(db_order_ids))

    payment_statuses: dict[UUID, str | None] = {}
    intent_ids_by_order: dict[UUID, UUID] = {}
    payment_ids_by_order: dict[UUID, UUID] = {}

    with connection.cursor() as cursor:
        order_cols = {
            col.name for col in connection.introspection.get_table_description(cursor, "orders")
        }
        select_cols = ["id"]
        for col_name in ("payment_status", "payment_intent_id", "payment_id"):
            if col_name in order_cols:
                select_cols.append(col_name)

        if len(select_cols) > 1:
            cursor.execute(
                f"SELECT {', '.join(select_cols)} FROM orders WHERE id IN ({placeholders})",
                db_order_ids,
            )
            for row in cursor.fetchall():
                mapping = dict(zip(select_cols, row))
                oid = UUID(str(mapping["id"]))
                if "payment_status" in mapping and mapping["payment_status"] is not None:
                    payment_statuses[oid] = str(mapping["payment_status"])
                if mapping.get("payment_intent_id") is not None:
                    intent_ids_by_order[oid] = UUID(str(mapping["payment_intent_id"]))
                if mapping.get("payment_id") is not None:
                    payment_ids_by_order[oid] = UUID(str(mapping["payment_id"]))

        tx_refs_by_order: dict[UUID, str | None] = {}
        tx_refs_by_intent: dict[UUID, str | None] = {}
        intent_statuses_by_order: dict[UUID, str | None] = {}
        intent_statuses_by_intent: dict[UUID, str | None] = {}

        if "payment_intents" in existing_tables:
            pi_cols = {
                col.name
                for col in connection.introspection.get_table_description(cursor, "payment_intents")
            }
            pi_select = ["id"]
            for col_name in ("order_id", "transaction_reference_number", "status"):
                if col_name in pi_cols:
                    pi_select.append(col_name)

            where_clauses: list[str] = []
            params: list[str] = []
            if "order_id" in pi_cols:
                where_clauses.append(f"order_id IN ({placeholders})")
                params.extend(db_order_ids)
            if intent_ids_by_order:
                unique_intents = list(dict.fromkeys(intent_ids_by_order.values()))
                db_intent_ids = [iid.hex if is_sqlite else str(iid) for iid in unique_intents]
                pi_placeholders = ", ".join(["%s"] * len(db_intent_ids))
                where_clauses.append(f"id IN ({pi_placeholders})")
                params.extend(db_intent_ids)

            if where_clauses and len(pi_select) > 1:
                cursor.execute(
                    f"SELECT {', '.join(pi_select)} FROM payment_intents WHERE {' OR '.join(where_clauses)}",
                    params,
                )
                for row in cursor.fetchall():
                    mapping = dict(zip(pi_select, row))
                    iid = UUID(str(mapping["id"]))
                    tx_ref_raw = mapping.get("transaction_reference_number")
                    tx_ref = str(tx_ref_raw) if tx_ref_raw is not None else None
                    pi_status_raw = mapping.get("status")
                    pi_status = str(pi_status_raw) if pi_status_raw is not None else None

                    tx_refs_by_intent[iid] = tx_ref
                    intent_statuses_by_intent[iid] = pi_status
                    if mapping.get("order_id") is not None:
                        linked_oid = UUID(str(mapping["order_id"]))
                        tx_refs_by_order[linked_oid] = tx_ref
                        intent_statuses_by_order[linked_oid] = pi_status

        if "payments" in existing_tables and payment_ids_by_order:
            missing_status_pids = [
                pid
                for oid, pid in payment_ids_by_order.items()
                if oid not in payment_statuses
            ]
            if missing_status_pids:
                pay_cols = {
                    col.name
                    for col in connection.introspection.get_table_description(cursor, "payments")
                }
                if "status" in pay_cols:
                    unique_pids = list(dict.fromkeys(missing_status_pids))
                    db_pids = [pid.hex if is_sqlite else str(pid) for pid in unique_pids]
                    pay_placeholders = ", ".join(["%s"] * len(db_pids))
                    cursor.execute(
                        f"SELECT id, status FROM payments WHERE id IN ({pay_placeholders})",
                        db_pids,
                    )
                    pay_status_map = {
                        UUID(str(r[0])): (str(r[1]) if r[1] is not None else None)
                        for r in cursor.fetchall()
                    }
                    for oid, pid in payment_ids_by_order.items():
                        if oid not in payment_statuses and pid in pay_status_map:
                            payment_statuses[oid] = pay_status_map[pid]

    for oid in order_ids:
        linked_iid = intent_ids_by_order.get(oid)
        intent_status = (
            intent_statuses_by_order.get(oid)
            or (intent_statuses_by_intent.get(linked_iid) if linked_iid else None)
        )
        p_status = payment_statuses.get(oid)
        if p_status is None:
            p_status = intent_status
        elif p_status == "PENDING" and intent_status in {
            "PAID",
            "CONFIRMED",
            "REFUND_REQUIRED",
            "REFUNDED",
            "FAILED",
        }:
            p_status = intent_status
        elif intent_status == "REFUNDED":
            p_status = "REFUNDED"
        tx_ref = tx_refs_by_order.get(oid)
        if tx_ref is None and linked_iid is not None:
            tx_ref = tx_refs_by_intent.get(linked_iid)
        result[oid] = (p_status, tx_ref)

    return result


def _serialize_order(
    obj: PublicOrder,
    items: list[PublicOrderItem],
    *,
    payment_status: str | None = None,
    transaction_reference_number: str | None = None,
) -> dict[str, Any]:
    return {
        "id": obj.id,
        "tenant_id": obj.tenant_id,
        "canteen_id": obj.canteen_id,
        "user_id": obj.user_id,
        "payment_id": obj.payment_id,
        "payment_status": payment_status,
        "transaction_reference_number": transaction_reference_number,
        "order_number": obj.order_number,
        "status": obj.status,
        "pickup_time": obj.pickup_time,
        "requested_pickup_time": obj.requested_pickup_time,
        "target_ready_by_time": obj.target_ready_by_time,
        "accepted_at": obj.accepted_at,
        "preparation_started_at": obj.preparation_started_at,
        "ready_at": obj.ready_at,
        "prep_time_minutes": obj.estimated_prep_duration_minutes,
        "is_takeaway": obj.is_takeaway,
        "idempotency_key": str(obj.idempotency_key) if obj.idempotency_key else None,
        "cancellation_reason": obj.cancellation_reason,
        "total_tax_amount": str(obj.total_tax_amount) if obj.total_tax_amount is not None else "0.00",
        "created_at": obj.created_at,
        "items": [
            {
                "id": it.id,
                "menu_item_id": it.menu_item_id,
                "quantity": it.quantity,
                "unit_price": str(it.unit_price) if it.unit_price is not None else "0.00",
            }
            for it in items
        ],
    }


class DjangoMenuRepository:
    def list_menu_items(self, canteen_id: UUID) -> list[dict[str, Any]]:
        return [
            _serialize_menu_item(m)
            for m in PublicMenuItem.objects.filter(canteen_id=canteen_id).order_by("category", "name")
        ]

    def get_menu_items_by_ids(self, item_ids: list[UUID], *, for_update: bool = False) -> list[dict[str, Any]]:
        if not item_ids:
            return []
        qs = _lock_qs(PublicMenuItem.objects.filter(id__in=item_ids).order_by("id"), for_update)
        return [_serialize_menu_item(m) for m in qs]

    def upsert_menu_item(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        item_id: UUID | None,
        entity: MenuItemEntity,
    ) -> dict[str, Any]:
        if not PublicCanteen.objects.filter(id=canteen_id, tenant_id=tenant_id).exists():
            raise NotFoundDomainException("Canteen not found.", code="CANTEEN_NOT_FOUND")
        defaults = {
            "tenant_id": tenant_id,
            "canteen_id": canteen_id,
            "name": entity.name,
            "short_description": entity.short_description,
            "price": entity.price,
            "veg_non_veg": entity.veg_non_veg,
            "category": entity.category,
            "prep_time_minutes": entity.prep_time_minutes,
            "gst_rate_percent": entity.gst_rate_percent,
            "hsn_code": entity.hsn_code or "996331",
            "inv_product_id": entity.inv_product_id,
            "is_sold_out": entity.is_sold_out,
            "updated_at": timezone.now(),
        }
        if item_id is not None:
            updated = PublicMenuItem.objects.filter(
                id=item_id,
                canteen_id=canteen_id,
                tenant_id=tenant_id,
            ).update(**defaults)
            if not updated:
                raise NotFoundDomainException("Menu item not found.", code="MENU_ITEM_NOT_FOUND")
            obj = PublicMenuItem.objects.get(id=item_id, canteen_id=canteen_id, tenant_id=tenant_id)
        else:
            obj = PublicMenuItem.objects.create(id=uuid.uuid4(), created_at=timezone.now(), **defaults)
        return _serialize_menu_item(obj)

    def partial_update_menu_item(
        self,
        *,
        canteen_id: UUID,
        item_id: UUID,
        updates: dict[str, Any],
        tenant_id: UUID | None = None,
    ) -> dict[str, Any] | None:
        filters: dict[str, Any] = {"id": item_id, "canteen_id": canteen_id}
        if tenant_id is not None:
            if not PublicCanteen.objects.filter(id=canteen_id, tenant_id=tenant_id).exists():
                return None
            filters["tenant_id"] = tenant_id
        updated = PublicMenuItem.objects.filter(**filters).update(
            **updates,
            updated_at=timezone.now(),
        )
        if not updated:
            return None
        return _serialize_menu_item(PublicMenuItem.objects.get(**filters))

    def delete_menu_item(
        self,
        *,
        canteen_id: UUID,
        item_id: UUID,
        tenant_id: UUID | None = None,
    ) -> bool:
        filters: dict[str, Any] = {"id": item_id, "canteen_id": canteen_id}
        if tenant_id is not None:
            if not PublicCanteen.objects.filter(id=canteen_id, tenant_id=tenant_id).exists():
                return False
            filters["tenant_id"] = tenant_id
        if not PublicMenuItem.objects.filter(**filters).exists():
            return False
        if PublicOrderItem.objects.filter(menu_item_id=item_id).exists():
            raise ConflictDomainException(
                "Cannot delete a menu item that appears in existing orders. Mark it sold out instead.",
                code="MENU_ITEM_IN_USE",
            )
        try:
            deleted, _ = PublicMenuItem.objects.filter(**filters).delete()
        except IntegrityError as exc:
            raise ConflictDomainException(
                "Cannot delete a menu item referenced by existing records.",
                code="MENU_ITEM_IN_USE",
            ) from exc
        return deleted > 0

    def sync_sold_out_for_product(self, *, product_id: UUID, is_sold_out: bool) -> None:
        PublicMenuItem.objects.filter(inv_product_id=product_id).update(
            is_sold_out=is_sold_out,
            updated_at=timezone.now(),
        )


class DjangoInventoryRepository:
    def list_products(self, canteen_id: UUID) -> list[dict[str, Any]]:
        return [
            _serialize_inv_product(p)
            for p in PublicInvProduct.objects.filter(canteen_id=canteen_id).order_by("product_name")
        ]

    def create_product(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        entity: InventoryProductEntity,
    ) -> dict[str, Any]:
        now = timezone.now()
        obj = PublicInvProduct.objects.create(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            canteen_id=canteen_id,
            product_name=entity.product_name,
            category=entity.category,
            product_type=entity.product_type,
            sku=entity.sku,
            purchase_price=entity.purchase_price,
            selling_price=entity.selling_price,
            current_stock=entity.current_stock,
            min_stock=entity.min_stock,
            created_at=now,
            updated_at=now,
        )
        return _serialize_inv_product(obj)

    def get_products_by_ids(self, product_ids: list[UUID], *, for_update: bool = False) -> list[dict[str, Any]]:
        if not product_ids:
            return []
        qs = _lock_qs(PublicInvProduct.objects.filter(id__in=product_ids).order_by("id"), for_update)
        return [_serialize_inv_product(p) for p in qs]

    def update_product_stock(self, *, product_id: UUID, new_stock: int) -> dict[str, Any]:
        PublicInvProduct.objects.filter(id=product_id).update(
            current_stock=new_stock,
            updated_at=timezone.now(),
        )
        return _serialize_inv_product(PublicInvProduct.objects.get(id=product_id))

    def append_transaction(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        product_id: UUID,
        transaction_type: str,
        quantity: int,
        notes: str,
        created_by: UUID,
        reference_id: UUID | None = None,
    ) -> dict[str, Any]:
        obj = PublicInvTransaction.objects.create(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            canteen_id=canteen_id,
            product_id=product_id,
            transaction_type=transaction_type,
            quantity=quantity,
            reference_id=reference_id,
            notes=notes,
            created_by=created_by,
            created_at=timezone.now(),
        )
        return {
            "id": obj.id,
            "product_id": obj.product_id,
            "transaction_type": obj.transaction_type,
            "quantity": obj.quantity,
            "reference_id": obj.reference_id,
            "notes": obj.notes,
            "created_by": obj.created_by,
            "created_at": obj.created_at,
        }

    def list_ledger(
        self,
        *,
        canteen_id: UUID,
        product_id: UUID | None,
        page: int,
        page_size: int,
    ) -> dict[str, Any]:
        qs = PublicInvTransaction.objects.filter(canteen_id=canteen_id).order_by("-created_at")
        if product_id is not None:
            qs = qs.filter(product_id=product_id)
        total, items = _paginate_queryset(qs, page, page_size)
        return {
            "count": total,
            "page": page,
            "page_size": page_size,
            "results": [
                {
                    "id": tx.id,
                    "product_id": tx.product_id,
                    "transaction_type": tx.transaction_type,
                    "quantity": tx.quantity,
                    "notes": tx.notes,
                    "created_by": tx.created_by,
                    "created_at": tx.created_at,
                }
                for tx in items
            ],
        }

    def upsert_daily_food(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        product_id: UUID,
        record_date: date,
        opening_quantity: int,
        sold_quantity: int,
        wasted_quantity: int,
    ) -> dict[str, Any]:
        obj, _ = PublicInvDailyFood.objects.update_or_create(
            product_id=product_id,
            record_date=record_date,
            defaults={
                "tenant_id": tenant_id,
                "canteen_id": canteen_id,
                "opening_quantity": opening_quantity,
                "sold_quantity": sold_quantity,
                "wasted_quantity": wasted_quantity,
                "updated_at": timezone.now(),
            },
        )
        return {
            "id": obj.id,
            "product_id": obj.product_id,
            "record_date": obj.record_date.isoformat(),
            "opening_quantity": obj.opening_quantity,
            "sold_quantity": obj.sold_quantity,
            "wasted_quantity": obj.wasted_quantity,
        }


class DjangoOrderRepository:
    def get_by_idempotency_key(
        self,
        *,
        tenant_id: UUID,
        user_id: UUID,
        idempotency_key: str,
    ) -> dict[str, Any] | None:
        order = PublicOrder.objects.filter(
            tenant_id=tenant_id,
            user_id=user_id,
            idempotency_key=idempotency_key,
        ).first()
        if order is None:
            return None
        items = list(PublicOrderItem.objects.filter(order_id=order.id))
        return _serialize_order(order, items)

    def get_order_by_id(self, order_id: UUID, *, for_update: bool = False) -> dict[str, Any] | None:
        qs = _lock_qs(PublicOrder.objects.filter(id=order_id), for_update)
        order = qs.first()
        if order is None:
            return None
        items = list(PublicOrderItem.objects.filter(order_id=order.id))
        return _serialize_order(order, items)

    def get_orders_by_ids(
        self,
        order_ids: list[UUID],
        *,
        for_update: bool = False,
    ) -> list[dict[str, Any]]:
        if not order_ids:
            return []
        sorted_ids = sorted(order_ids)
        qs = _lock_qs(PublicOrder.objects.filter(id__in=sorted_ids).order_by("id"), for_update)
        orders = list(qs)
        if not orders:
            return []
        items_by_order: dict[UUID, list[PublicOrderItem]] = {}
        for it in PublicOrderItem.objects.filter(order_id__in=[o.id for o in orders]):
            items_by_order.setdefault(it.order_id, []).append(it)
        return [_serialize_order(o, items_by_order.get(o.id, [])) for o in orders]

    def batch_mark_orders_preparing(
        self,
        *,
        order_ids: list[UUID],
        preparation_started_at: datetime,
    ) -> list[dict[str, Any]]:
        if not order_ids:
            return []
        sorted_ids = sorted(order_ids)
        PublicOrder.objects.filter(id__in=sorted_ids).update(
            status="PREPARING",
            preparation_started_at=preparation_started_at,
        )
        return self.get_orders_by_ids(sorted_ids, for_update=False)

    def list_orders_for_delay_broadcast(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        slot_label: str,
        statuses: tuple[str, ...],
        for_update: bool = False,
    ) -> list[dict[str, Any]]:
        qs = _lock_qs(
            PublicOrder.objects.filter(
                tenant_id=tenant_id,
                canteen_id=canteen_id,
                pickup_time=slot_label,
                status__in=statuses,
            ).order_by("id"),
            for_update,
        )
        orders = list(qs)
        if not orders:
            return []
        items_by_order: dict[UUID, list[PublicOrderItem]] = {}
        for it in PublicOrderItem.objects.filter(order_id__in=[o.id for o in orders]):
            items_by_order.setdefault(it.order_id, []).append(it)
        return [_serialize_order(o, items_by_order.get(o.id, [])) for o in orders]

    def shift_orders_target_ready_by_time(
        self,
        *,
        order_ids: list[UUID],
        delay_minutes: int,
    ) -> list[dict[str, Any]]:
        if not order_ids:
            return []
        sorted_ids = sorted(order_ids)
        delta = timedelta(minutes=delay_minutes)
        orders = list(PublicOrder.objects.filter(id__in=sorted_ids).order_by("id"))
        for order_obj in orders:
            if order_obj.target_ready_by_time is None:
                raise ConflictDomainException(
                    f"Order '{order_obj.id}' has no target_ready_by_time and cannot be delayed.",
                    code="MISSING_TARGET_READY_TIME",
                )
        for order_obj in orders:
            order_obj.target_ready_by_time = order_obj.target_ready_by_time + delta
            order_obj.save(update_fields=["target_ready_by_time"])
        return self.get_orders_by_ids(sorted_ids, for_update=False)

    def create_order_delay_log(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        slot_label: str,
        delay_minutes: int,
        reason: str,
        affected_orders_count: int,
        broadcast_by: UUID,
    ) -> dict[str, Any]:
        obj = PublicOrderDelayLog.objects.create(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            canteen_id=canteen_id,
            slot_label=slot_label,
            delay_minutes=delay_minutes,
            reason=reason,
            affected_orders_count=affected_orders_count,
            broadcast_by=broadcast_by,
            created_at=timezone.now(),
        )
        return {
            "id": obj.id,
            "tenant_id": obj.tenant_id,
            "canteen_id": obj.canteen_id,
            "slot_label": obj.slot_label,
            "delay_minutes": obj.delay_minutes,
            "reason": obj.reason,
            "affected_orders_count": obj.affected_orders_count,
            "broadcast_by": obj.broadcast_by,
            "created_at": obj.created_at,
        }

    def _list_orders_for_user_by_statuses(
        self,
        *,
        tenant_id: UUID,
        user_id: UUID,
        statuses: tuple[str, ...],
    ) -> list[dict[str, Any]]:
        orders = list(
            PublicOrder.objects.filter(
                tenant_id=tenant_id,
                user_id=user_id,
                status__in=statuses,
            ).order_by("-created_at")
        )
        if not orders:
            return []
        order_ids = [o.id for o in orders]
        items_by_order: dict[UUID, list[PublicOrderItem]] = {}
        for it in PublicOrderItem.objects.filter(order_id__in=order_ids):
            items_by_order.setdefault(it.order_id, []).append(it)
        payment_details = fetch_orders_payment_details(order_ids)
        return [
            _serialize_order(
                o,
                items_by_order.get(o.id, []),
                payment_status=payment_details.get(o.id, (None, None))[0],
                transaction_reference_number=payment_details.get(o.id, (None, None))[1],
            )
            for o in orders
        ]

    def list_active_orders_for_user(self, *, tenant_id: UUID, user_id: UUID) -> list[dict[str, Any]]:
        return self._list_orders_for_user_by_statuses(
            tenant_id=tenant_id,
            user_id=user_id,
            statuses=ACTIVE_ORDER_STATUSES,
        )

    def list_order_history_for_user(self, *, tenant_id: UUID, user_id: UUID) -> list[dict[str, Any]]:
        return self._list_orders_for_user_by_statuses(
            tenant_id=tenant_id,
            user_id=user_id,
            statuses=HISTORY_ORDER_STATUSES,
        )

    def list_kitchen_queue_orders(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        statuses: tuple[str, ...],
    ) -> list[dict[str, Any]]:
        orders = list(
            PublicOrder.objects.filter(
                tenant_id=tenant_id,
                canteen_id=canteen_id,
                status__in=statuses,
            ).order_by("target_ready_by_time", "created_at")
        )
        if not orders:
            return []

        orders.sort(key=lambda o: (o.target_ready_by_time or o.created_at, o.created_at))

        order_ids = [o.id for o in orders]
        payment_details = fetch_orders_payment_details(order_ids)
        order_items = list(PublicOrderItem.objects.filter(order_id__in=order_ids))
        items_by_order: dict[UUID, list[PublicOrderItem]] = {}
        menu_item_ids: set[UUID] = set()
        for it in order_items:
            items_by_order.setdefault(it.order_id, []).append(it)
            menu_item_ids.add(it.menu_item_id)

        menu_map = {
            row["id"]: row
            for row in PublicMenuItem.objects.filter(id__in=menu_item_ids).values(
                "id",
                "name",
                "veg_non_veg",
                "category",
            )
        }

        cards: list[dict[str, Any]] = []
        for order in orders:
            card_items = []
            for it in items_by_order.get(order.id, []):
                menu_info = menu_map.get(it.menu_item_id, {})
                card_items.append(
                    {
                        "id": it.id,
                        "menu_item_id": it.menu_item_id,
                        "item_name": menu_info.get("name"),
                        "veg_non_veg": menu_info.get("veg_non_veg"),
                        "category": menu_info.get("category"),
                        "quantity": it.quantity,
                        "unit_price": str(it.unit_price) if it.unit_price is not None else "0.00",
                    }
                )
            p_status, tx_ref = payment_details.get(order.id, (None, None))
            cards.append(
                {
                    "id": order.id,
                    "order_number": order.order_number,
                    "status": order.status,
                    "payment_status": p_status,
                    "transaction_reference_number": tx_ref,
                    "pickup_time": order.pickup_time,
                    "requested_pickup_time": order.requested_pickup_time,
                    "target_ready_by_time": order.target_ready_by_time,
                    "prep_time_minutes": order.estimated_prep_duration_minutes,
                    "is_takeaway": order.is_takeaway,
                    "accepted_at": order.accepted_at,
                    "preparation_started_at": order.preparation_started_at,
                    "ready_at": order.ready_at,
                    "created_at": order.created_at,
                    "items": card_items,
                }
            )
        return cards

    def next_daily_order_number(self, *, canteen_id: UUID, order_date: date) -> int:
        cid_val = canteen_id.hex if connection.vendor == "sqlite" else str(canteen_id)
        with connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO canteen_daily_sequences (canteen_id, seq_date, last_value)
                VALUES (%s, %s, 1)
                ON CONFLICT (canteen_id, seq_date)
                DO UPDATE SET last_value = canteen_daily_sequences.last_value + 1
                RETURNING last_value
                """,
                [cid_val, order_date.isoformat()],
            )
            row = cursor.fetchone()
            return int(row[0])

    def create_order_with_items(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        user_id: UUID,
        order_number: int,
        pickup_time: str,
        requested_pickup_time: str,
        target_ready_by_time: datetime,
        prep_time_minutes: int,
        is_takeaway: bool,
        idempotency_key: str,
        subtotal_amount: Decimal,
        total_tax_amount: Decimal,
        total_amount: Decimal,
        items: list[dict[str, Any]],
        payment_id: UUID | None = None,
        payment_intent_id: UUID | None = None,
        payment_status: str = "PENDING",
    ) -> dict[str, Any]:
        now = timezone.now()
        order = PublicOrder.objects.create(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            canteen_id=canteen_id,
            user_id=user_id,
            payment_id=payment_id,
            payment_intent_id=payment_intent_id,
            payment_status=payment_status,
            order_number=order_number,
            status="PLACED",
            pickup_time=pickup_time,
            requested_pickup_time=target_ready_by_time,
            estimated_prep_duration_minutes=prep_time_minutes,
            target_ready_by_time=target_ready_by_time,
            is_takeaway=is_takeaway,
            idempotency_key=UUID(idempotency_key),
            total_tax_amount=total_tax_amount,
            created_at=now,
        )
        created_items = [
            PublicOrderItem.objects.create(
                id=uuid.uuid4(),
                order_id=order.id,
                menu_item_id=it["menu_item_id"],
                quantity=it["quantity"],
                unit_price=it["unit_price"],
            )
            for it in items
        ]
        result = _serialize_order(order, created_items)
        result["subtotal_amount"] = str(subtotal_amount)
        result["total_amount"] = str(total_amount)
        return result

    def create_order_for_payment_intent(
        self,
        *,
        intent_id: UUID,
        tenant_id: UUID,
        canteen_id: UUID,
        user_id: UUID,
        pickup_slot: datetime,
        pickup_time: str,
        subtotal_amount: Decimal,
        total_tax_amount: Decimal,
        total_amount: Decimal,
        items: list[dict[str, Any]],
        is_takeaway: bool = False,
    ) -> dict[str, Any]:
        existing = PublicOrder.objects.filter(payment_intent_id=intent_id).first()
        if existing is not None:
            order_items = list(PublicOrderItem.objects.filter(order_id=existing.id))
            return _serialize_order(existing, order_items)

        pickup_time_ist = pickup_slot.astimezone(IST)
        order_number = self.next_daily_order_number(
            canteen_id=canteen_id,
            order_date=pickup_time_ist.date(),
        )
        return self.create_order_with_items(
            tenant_id=tenant_id,
            canteen_id=canteen_id,
            user_id=user_id,
            order_number=order_number,
            pickup_time=pickup_time,
            requested_pickup_time=pickup_slot.isoformat(),
            target_ready_by_time=pickup_slot,
            prep_time_minutes=10,
            is_takeaway=bool(is_takeaway),
            idempotency_key=str(intent_id),
            subtotal_amount=subtotal_amount,
            total_tax_amount=total_tax_amount,
            total_amount=total_amount,
            items=items,
            payment_intent_id=intent_id,
            payment_status="PAID",
        )

    def update_order_status(
        self,
        *,
        order_id: UUID,
        status: str,
        cancellation_reason: str | None = None,
        accepted_at: datetime | None = None,
        preparation_started_at: datetime | None = None,
        ready_at: datetime | None = None,
    ) -> dict[str, Any]:
        updates: dict[str, Any] = {"status": status}
        if cancellation_reason is not None:
            updates["cancellation_reason"] = cancellation_reason
        if accepted_at is not None:
            updates["accepted_at"] = accepted_at
        if preparation_started_at is not None:
            updates["preparation_started_at"] = preparation_started_at
        if ready_at is not None:
            updates["ready_at"] = ready_at
        PublicOrder.objects.filter(id=order_id).update(**updates)
        return self.get_order_by_id(order_id)  # type: ignore[return-value]

    def get_otp_challenge(self, order_id: UUID, *, for_update: bool = False) -> dict[str, Any] | None:
        qs = _lock_qs(
            PublicOrderOtpChallenge.objects.filter(
                order_id=order_id,
                status__in=("ACTIVE", "LOCKED"),
            ).order_by("-created_at"),
            for_update,
        )
        obj = qs.first()
        if obj is None:
            return None
        return {
            "id": obj.id,
            "order_id": obj.order_id,
            "status": obj.status,
            "otp_hash": obj.otp_hash,
            "attempts": obj.attempts,
            "max_attempts": obj.max_attempts,
            "expires_at": obj.expires_at,
            "resend_available_at": obj.resend_available_at,
        }

    def upsert_otp_challenge(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        user_id: UUID,
        order_id: UUID,
        otp_hash: str,
        expires_at: datetime,
        resend_available_at: datetime,
        max_attempts: int,
    ) -> dict[str, Any]:
        existing = PublicOrderOtpChallenge.objects.filter(order_id=order_id, status="ACTIVE").first()
        if existing is not None:
            existing.otp_hash = otp_hash
            existing.attempts = 0
            existing.max_attempts = max_attempts
            existing.expires_at = expires_at
            existing.resend_available_at = resend_available_at
            existing.save(update_fields=["otp_hash", "attempts", "max_attempts", "expires_at", "resend_available_at"])
            obj = existing
        else:
            obj = PublicOrderOtpChallenge.objects.create(
                id=uuid.uuid4(),
                tenant_id=tenant_id,
                canteen_id=canteen_id,
                user_id=user_id,
                order_id=order_id,
                otp_hash=otp_hash,
                attempts=0,
                max_attempts=max_attempts,
                expires_at=expires_at,
                resend_available_at=resend_available_at,
                status="ACTIVE",
                created_at=timezone.now(),
            )
        return {
            "id": obj.id,
            "order_id": obj.order_id,
            "expires_at": obj.expires_at,
            "resend_available_at": obj.resend_available_at,
        }


class DjangoFavoriteRepository:
    def list_favorites(self, *, tenant_id: UUID, user_id: UUID) -> list[dict[str, Any]]:
        rows = PublicUserFavorite.objects.filter(tenant_id=tenant_id, user_id=user_id).order_by("-created_at")
        return [
            {
                "id": f.id,
                "favorite_type": f.favorite_type,
                "canteen_id": f.canteen_id,
                "menu_item_id": f.menu_item_id,
                "preset_name": f.preset_name,
                "preset_items": list(f.preset_items or []),
                "created_at": f.created_at,
            }
            for f in rows
        ]

    def get_favorite_by_id(self, *, favorite_id: UUID, user_id: UUID) -> dict[str, Any] | None:
        f = PublicUserFavorite.objects.filter(id=favorite_id, user_id=user_id).first()
        if f is None:
            return None
        return {
            "id": f.id,
            "tenant_id": f.tenant_id,
            "favorite_type": f.favorite_type,
            "canteen_id": f.canteen_id,
            "menu_item_id": f.menu_item_id,
            "preset_name": f.preset_name,
            "preset_items": list(f.preset_items or []),
        }

    def create_favorite(
        self,
        *,
        tenant_id: UUID,
        user_id: UUID,
        favorite_type: str,
        canteen_id: UUID,
        menu_item_id: UUID | None,
        preset_name: str | None,
        preset_items: list[dict[str, Any]] | None,
    ) -> dict[str, Any]:
        serialized_preset = [
            {"menu_item_id": str(it["menu_item_id"]), "quantity": int(it.get("quantity", 1))}
            for it in (preset_items or [])
        ]
        f = PublicUserFavorite.objects.create(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            user_id=user_id,
            favorite_type=favorite_type,
            canteen_id=canteen_id,
            menu_item_id=menu_item_id,
            preset_name=preset_name,
            preset_items=serialized_preset,
            created_at=timezone.now(),
        )
        return {
            "id": f.id,
            "favorite_type": f.favorite_type,
            "canteen_id": f.canteen_id,
            "menu_item_id": f.menu_item_id,
            "preset_name": f.preset_name,
            "preset_items": list(f.preset_items or []),
            "created_at": f.created_at,
        }

    def delete_favorite(self, *, favorite_id: UUID, user_id: UUID) -> bool:
        deleted, _ = PublicUserFavorite.objects.filter(id=favorite_id, user_id=user_id).delete()
        return deleted > 0


class DjangoReviewRepository:
    def list_reviews_for_canteen(self, *, canteen_id: UUID, unanswered_only: bool) -> list[dict[str, Any]]:
        order_ids = PublicOrder.objects.filter(canteen_id=canteen_id).values_list("id", flat=True)
        qs = PublicItemReview.objects.filter(order_id__in=order_ids).order_by("-created_at")
        if unanswered_only:
            qs = qs.filter(admin_reply__isnull=True)
        return [
            {
                "id": r.id,
                "order_id": r.order_id,
                "menu_item_id": r.menu_item_id,
                "user_id": r.user_id,
                "rating": r.rating,
                "feedback_text": r.feedback_text,
                "admin_reply": r.admin_reply,
                "created_at": r.created_at,
            }
            for r in qs
        ]

    def get_review_by_id(self, review_id: UUID) -> dict[str, Any] | None:
        r = PublicItemReview.objects.filter(id=review_id).first()
        if r is None:
            return None
        canteen_id = PublicOrder.objects.filter(id=r.order_id).values_list("canteen_id", flat=True).first()
        return {
            "id": r.id,
            "tenant_id": r.tenant_id,
            "canteen_id": canteen_id,
            "order_id": r.order_id,
            "menu_item_id": r.menu_item_id,
            "user_id": r.user_id,
            "rating": r.rating,
            "feedback_text": r.feedback_text,
            "admin_reply": r.admin_reply,
        }

    def existing_review_item_ids(self, *, order_id: UUID) -> set[UUID]:
        return set(PublicItemReview.objects.filter(order_id=order_id).values_list("menu_item_id", flat=True))

    def create_reviews(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        order_id: UUID,
        user_id: UUID,
        reviews: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        now = timezone.now()
        created = []
        for r in reviews:
            obj = PublicItemReview.objects.create(
                id=uuid.uuid4(),
                tenant_id=tenant_id,
                order_id=order_id,
                menu_item_id=r["menu_item_id"],
                user_id=user_id,
                rating=r["rating"],
                feedback_text=r["feedback_text"],
                created_at=now,
            )
            created.append(
                {
                    "id": obj.id,
                    "order_id": obj.order_id,
                    "menu_item_id": obj.menu_item_id,
                    "rating": obj.rating,
                    "feedback_text": obj.feedback_text,
                    "created_at": obj.created_at,
                }
            )
        return created

    def save_admin_reply(
        self,
        *,
        review_id: UUID,
        admin_reply: str,
    ) -> dict[str, Any]:
        PublicItemReview.objects.filter(id=review_id).update(admin_reply=admin_reply)
        return self.get_review_by_id(review_id)  # type: ignore[return-value]


class DjangoNotificationRepository:
    def create_notification(
        self,
        *,
        user_id: UUID,
        order_id: UUID | None,
        order_number: int | None,
        status: str,
        title: str,
        message: str,
    ) -> dict[str, Any]:
        obj = PublicUserNotification.objects.create(
            id=f"notif_{uuid.uuid4().hex}",
            user_id=user_id,
            order_id=order_id,
            order_number=order_number,
            status=status,
            title=title,
            message=message,
            read=False,
            created_at=timezone.now(),
        )
        return {"id": obj.id, "title": obj.title, "status": obj.status}

    def list_user_device_tokens(self, *, user_id: UUID) -> list[str]:
        return list(
            PublicUserDevice.objects.filter(user_id=user_id, is_active=True).values_list("push_token", flat=True)
        )


def _serialize_payment_intent(obj: V2PaymentIntentModel) -> dict[str, Any]:
    return {
        "id": obj.id,
        "tenant_id": obj.tenant_id,
        "canteen_id": obj.canteen_id,
        "user_id": obj.user_id,
        "order_id": obj.order_id,
        "provider": obj.provider,
        "provider_order_id": obj.provider_order_id,
        "amount_paise": int(obj.amount_paise),
        "currency": obj.currency,
        "status": obj.status,
        "cart_snapshot": dict(obj.cart_snapshot) if isinstance(obj.cart_snapshot, dict) else {},
        "pickup_slot": obj.pickup_slot,
        "expires_at": obj.expires_at,
        "created_at": obj.created_at,
    }


class DjangoPaymentIntentRepository:
    def lock_expired_unpaid_intents(
        self,
        *,
        now_utc: datetime,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        qs = _lock_qs_skip_locked(
            V2PaymentIntentModel.objects.filter(
                status__in=["CREATED", "PENDING"],
                order_id__isnull=True,
                expires_at__lte=now_utc,
            ).order_by("expires_at", "id"),
            for_update=True,
        )[:limit]
        return [_serialize_payment_intent(obj) for obj in qs]

    def mark_intent_expired(
        self,
        *,
        intent_id: UUID,
        cart_snapshot: dict[str, Any],
        updated_at: datetime,
    ) -> dict[str, Any]:
        V2PaymentIntentModel.objects.filter(id=intent_id).update(
            status="EXPIRED",
            cart_snapshot=cart_snapshot,
        )
        return _serialize_payment_intent(V2PaymentIntentModel.objects.get(id=intent_id))


def _serialize_auth_orphan(obj: PublicAuthOrphanAuditLog) -> dict[str, Any]:
    return {
        "id": str(obj.id),
        "auth_user_id": str(obj.auth_user_id),
        "tenant_id": str(obj.tenant_id),
        "operation": obj.operation,
        "status": obj.status,
        "failure_reason": obj.failure_reason,
        "attempt_count": int(obj.attempt_count),
        "created_at": obj.created_at.isoformat() if obj.created_at else None,
        "last_attempted_at": obj.last_attempted_at.isoformat() if obj.last_attempted_at else None,
        "resolved_at": obj.resolved_at.isoformat() if obj.resolved_at else None,
    }


class DjangoAuthOrphanAuditRepository:
    def record_orphan(
        self,
        *,
        auth_user_id: UUID,
        tenant_id: UUID,
        operation: str,
        failure_reason: str,
        attempted_at: datetime,
    ) -> dict[str, Any]:
        with transaction.atomic():
            existing = _lock_qs(
                PublicAuthOrphanAuditLog.objects.filter(
                    auth_user_id=auth_user_id,
                    operation=operation,
                ).exclude(status="RESOLVED"),
                True,
            ).first()
            if existing is not None:
                existing.status = "FAILED"
                existing.failure_reason = failure_reason
                existing.attempt_count = int(existing.attempt_count) + 1
                existing.last_attempted_at = attempted_at
                existing.save(
                    update_fields=[
                        "status",
                        "failure_reason",
                        "attempt_count",
                        "last_attempted_at",
                    ]
                )
                return _serialize_auth_orphan(existing)

            created = PublicAuthOrphanAuditLog.objects.create(
                auth_user_id=auth_user_id,
                tenant_id=tenant_id,
                operation=operation,
                status="FAILED",
                failure_reason=failure_reason,
                attempt_count=1,
                created_at=attempted_at,
                last_attempted_at=attempted_at,
            )
            return _serialize_auth_orphan(created)

    def list_orphans(
        self,
        *,
        tenant_id: UUID | None = None,
        status: str | None = None,
        page: int = 1,
        page_size: int = 25,
    ) -> dict[str, Any]:
        qs = PublicAuthOrphanAuditLog.objects.all().order_by("-last_attempted_at", "-created_at")
        if tenant_id is not None:
            qs = qs.filter(tenant_id=tenant_id)
        if status:
            qs = qs.filter(status=status)
        total, items = _paginate_queryset(qs, page, page_size)
        return {
            "count": total,
            "page": page,
            "page_size": page_size,
            "results": [_serialize_auth_orphan(obj) for obj in items],
        }

    def get_for_update(self, orphan_id: UUID) -> dict[str, Any] | None:
        obj = _lock_qs(
            PublicAuthOrphanAuditLog.objects.filter(id=orphan_id),
            True,
        ).first()
        return _serialize_auth_orphan(obj) if obj is not None else None

    def claim_for_retry(self, orphan_id: UUID) -> dict[str, Any]:
        obj = PublicAuthOrphanAuditLog.objects.get(id=orphan_id)
        obj.status = "PENDING"
        obj.save(update_fields=["status"])
        return _serialize_auth_orphan(obj)

    def mark_resolved(
        self,
        *,
        orphan_id: UUID,
        resolved_at: datetime,
    ) -> dict[str, Any]:
        obj = PublicAuthOrphanAuditLog.objects.get(id=orphan_id)
        obj.status = "RESOLVED"
        obj.resolved_at = resolved_at
        obj.last_attempted_at = resolved_at
        obj.attempt_count = int(obj.attempt_count) + 1
        obj.save(update_fields=["status", "resolved_at", "last_attempted_at", "attempt_count"])
        return _serialize_auth_orphan(obj)

    def mark_retry_failed(
        self,
        *,
        orphan_id: UUID,
        failure_reason: str,
        attempted_at: datetime,
    ) -> dict[str, Any]:
        obj = PublicAuthOrphanAuditLog.objects.get(id=orphan_id)
        obj.status = "FAILED"
        obj.failure_reason = failure_reason
        obj.last_attempted_at = attempted_at
        obj.attempt_count = int(obj.attempt_count) + 1
        obj.save(update_fields=["status", "failure_reason", "last_attempted_at", "attempt_count"])
        return _serialize_auth_orphan(obj)
