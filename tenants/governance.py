"""PRD 4B: University Governance application services and REST API views."""

from datetime import time
from uuid import UUID

from django.apps import apps
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.utils import timezone as dj_timezone
from rest_framework import serializers, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import AdminProvisioningAuditLog, StrikeAudit, User, UserRole
from accounts.permissions import IsUniAdmin, PasswordSetupCompletePermission
from canteens.models import Canteen, CanteenTaxConfig, LunchSlotConfig
from config.exceptions import (
    ActiveOrdersExistException,
    SkipTrayException,
    TenantAccessDeniedException,
    TenantSuspendedException,
    UserSuspendedException,
)
from tenants.models import Tenant, TenantSettings


DEFAULT_LUNCH_SLOTS = [
    ("12:00-12:30", time(12, 0), time(12, 30)),
    ("12:30-13:00", time(12, 30), time(13, 0)),
    ("13:00-13:30", time(13, 0), time(13, 30)),
]

ACTIVE_ORDER_STATUSES = ("PLACED", "ACCEPTED", "PREPARING", "READY")


def verify_tenant_access(actor: User, request_tenant: Tenant | None) -> Tenant:
    """Enforce active tenant and actor.tenant_id == resolved_tenant.id."""
    if actor.is_suspended:
        raise UserSuspendedException("Your account is currently suspended.")

    tenant = request_tenant or actor.tenant
    if tenant is None:
        raise TenantAccessDeniedException("Tenant context could not be resolved.")
    if not tenant.is_active:
        raise TenantSuspendedException("This university tenant is currently suspended.")

    if actor.role != UserRole.SUPER_ADMIN and str(actor.tenant_id) != str(tenant.id):
        raise TenantAccessDeniedException("Cross-tenant access is denied.")
    return tenant


def rotate_supabase_password(user: User, new_password: str) -> None:
    """
    Hook for rotating temporary credentials via Supabase Auth Admin API.
    In local/Django-only mode this is a no-op; mocked in integration tests.
    """
    return None


def _count_active_orders_for_canteen(canteen_id: UUID) -> int:
    try:
        order_model = apps.get_model("orders", "Order")
    except LookupError:
        return 0
    return order_model.objects.filter(
        canteen_id=canteen_id,
        status__in=ACTIVE_ORDER_STATUSES,
    ).count()


def _paginate_queryset(queryset, request, serializer_fn, page_size: int = 20) -> dict:
    page_num = request.GET.get("page", 1)
    paginator = Paginator(queryset, page_size)
    page_obj = paginator.get_page(page_num)
    return {
        "count": paginator.count,
        "num_pages": paginator.num_pages,
        "page": page_obj.number,
        "results": [serializer_fn(obj) for obj in page_obj.object_list],
    }


# --- Serializers ---

class CompletePasswordSetupSerializer(serializers.Serializer):
    new_password = serializers.CharField(min_length=8, write_only=True)


class TenantSettingsUpdateSerializer(serializers.Serializer):
    display_name = serializers.CharField(max_length=120)
    logo_url = serializers.URLField(required=False, allow_blank=True, default="")
    primary_color = serializers.CharField(max_length=7)
    timezone = serializers.CharField(max_length=64, default="Asia/Kolkata")


class GovernanceCreateCanteenSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=150)
    code = serializers.CharField(max_length=32, required=False, allow_blank=True, default="")


class ProvisionCanteenAdminSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=150)
    email = serializers.EmailField()
    password = serializers.CharField(min_length=8, write_only=True)
    canteen_id = serializers.UUIDField()


class ResetStrikesSerializer(serializers.Serializer):
    reason = serializers.CharField(min_length=3)


# --- Views ---

class AccountsMeV1View(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        tenant = verify_tenant_access(request.user, getattr(request, "tenant", None))
        ts = getattr(tenant, "settings", None)
        return Response(
            {
                "id": str(request.user.id),
                "email": request.user.email,
                "full_name": request.user.full_name,
                "role": request.user.role,
                "tenant_id": str(tenant.id),
                "canteen_id": str(request.user.canteen_id) if request.user.canteen_id else None,
                "must_change_password": request.user.must_change_password,
                "strike_count": request.user.strike_count,
                "suspended_until": (
                    request.user.suspended_until.isoformat()
                    if request.user.suspended_until
                    else None
                ),
                "tenant_settings": {
                    "display_name": ts.display_name if ts else tenant.name,
                    "logo_url": ts.logo_url if ts else "",
                    "primary_color": ts.primary_color if ts else "#1B365D",
                    "timezone": ts.timezone if ts else "Asia/Kolkata",
                },
            },
            status=status.HTTP_200_OK,
        )


class CompletePasswordSetupV1View(APIView):
    permission_classes = [IsAuthenticated]

    @transaction.atomic
    def post(self, request):
        verify_tenant_access(request.user, getattr(request, "tenant", None))
        serializer = CompletePasswordSetupSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        new_password = serializer.validated_data["new_password"]

        try:
            validate_password(new_password, user=request.user)
        except DjangoValidationError as exc:
            return Response({"detail": exc.messages}, status=status.HTTP_400_BAD_REQUEST)

        rotate_supabase_password(request.user, new_password)
        request.user.set_password(new_password)
        request.user.must_change_password = False
        request.user.save(update_fields=["password", "must_change_password"])

        AdminProvisioningAuditLog.objects.create(
            actor=request.user,
            target_user=request.user,
            tenant=request.user.tenant,
            assigned_role=request.user.role,
            action="PASSWORD_ROTATED",
            canteen_id=request.user.canteen_id,
        )
        return Response({"detail": "Password setup completed."}, status=status.HTTP_200_OK)


class CurrentTenantSettingsV1View(APIView):
    permission_classes = [IsUniAdmin]

    @transaction.atomic
    def put(self, request):
        tenant = verify_tenant_access(request.user, getattr(request, "tenant", None))
        serializer = TenantSettingsUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        ts, _ = TenantSettings.objects.get_or_create(
            tenant=tenant,
            defaults={"display_name": data["display_name"]},
        )
        ts.display_name = data["display_name"].strip()
        ts.logo_url = data.get("logo_url", "")
        ts.primary_color = data["primary_color"].strip()
        ts.timezone = (data.get("timezone") or "Asia/Kolkata").strip()
        try:
            ts.clean()
        except DjangoValidationError as exc:
            return Response(exc.message_dict, status=status.HTTP_400_BAD_REQUEST)
        ts.save()

        AdminProvisioningAuditLog.objects.create(
            actor=request.user,
            target_user=request.user,
            tenant=tenant,
            assigned_role=request.user.role,
            action="TENANT_SETTINGS_UPDATED",
            details={"display_name": ts.display_name, "primary_color": ts.primary_color, "timezone": ts.timezone},
        )
        return Response(
            {
                "display_name": ts.display_name,
                "logo_url": ts.logo_url,
                "primary_color": ts.primary_color,
                "timezone": ts.timezone,
            },
            status=status.HTTP_200_OK,
        )


class GovernanceCanteensV1View(APIView):
    def get_permissions(self):
        if self.request.method == "POST":
            return [IsUniAdmin(), PasswordSetupCompletePermission()]
        return [IsAuthenticated(), PasswordSetupCompletePermission()]

    def get(self, request):
        tenant = verify_tenant_access(request.user, getattr(request, "tenant", None))
        canteens = Canteen.objects.filter(tenant=tenant).order_by("name")
        return Response(
            [
                {
                    "id": str(c.id),
                    "tenant_id": str(c.tenant_id),
                    "name": c.name,
                    "code": c.code,
                    "is_open": c.is_open,
                    "is_active": c.is_active,
                }
                for c in canteens
            ],
            status=status.HTTP_200_OK,
        )

    @transaction.atomic
    def post(self, request):
        tenant = verify_tenant_access(request.user, getattr(request, "tenant", None))
        serializer = GovernanceCreateCanteenSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        name = serializer.validated_data["name"].strip()
        if Canteen.objects.filter(tenant=tenant, name=name).exists():
            return Response(
                {"detail": "A canteen with this name already exists in this tenant."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        canteen = Canteen.objects.create(
            tenant=tenant,
            name=name,
            code=serializer.validated_data.get("code", "").strip(),
        )
        for label, start_t, end_t in DEFAULT_LUNCH_SLOTS:
            LunchSlotConfig.objects.create(
                canteen=canteen,
                slot_label=label,
                start_time=start_t,
                end_time=end_t,
            )
        CanteenTaxConfig.objects.create(canteen=canteen)

        return Response(
            {
                "id": str(canteen.id),
                "tenant_id": str(canteen.tenant_id),
                "name": canteen.name,
                "code": canteen.code,
                "is_open": canteen.is_open,
                "is_active": canteen.is_active,
            },
            status=status.HTTP_201_CREATED,
        )


class GovernanceDeleteCanteenV1View(APIView):
    permission_classes = [IsUniAdmin]

    @transaction.atomic
    def delete(self, request, canteen_id: UUID):
        tenant = verify_tenant_access(request.user, getattr(request, "tenant", None))
        canteen = Canteen.objects.select_for_update().filter(id=canteen_id).first()
        if canteen is None:
            return Response({"detail": "Canteen not found."}, status=status.HTTP_404_NOT_FOUND)
        if str(canteen.tenant_id) != str(tenant.id):
            raise TenantAccessDeniedException("Cannot delete a canteen belonging to another tenant.")

        active_count = _count_active_orders_for_canteen(canteen.id)
        if active_count > 0:
            raise ActiveOrdersExistException(active_count)

        canteen.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class ProvisionCanteenAdminV1View(APIView):
    permission_classes = [IsUniAdmin]

    @transaction.atomic
    def post(self, request):
        tenant = verify_tenant_access(request.user, getattr(request, "tenant", None))
        serializer = ProvisionCanteenAdminSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        canteen = Canteen.objects.filter(id=data["canteen_id"]).first()
        if canteen is None:
            return Response({"detail": "Canteen not found."}, status=status.HTTP_404_NOT_FOUND)
        if str(canteen.tenant_id) != str(tenant.id):
            raise TenantAccessDeniedException("Cannot provision admin for another tenant's canteen.")

        email = User.objects.normalize_email(data["email"]).lower().strip()
        if User.objects.filter(email=email).exists():
            return Response({"email": "A user with this email already exists."}, status=status.HTTP_400_BAD_REQUEST)

        admin_user = User.objects.create_user(
            email=email,
            password=data["password"],
            full_name=data["name"].strip(),
            role=UserRole.CANTEEN_ADMIN,
            tenant=tenant,
            canteen_id=canteen.id,
            must_change_password=True,
        )
        AdminProvisioningAuditLog.objects.create(
            actor=request.user,
            target_user=admin_user,
            tenant=tenant,
            assigned_role=UserRole.CANTEEN_ADMIN,
            action="CANTEEN_ADMIN_PROVISIONED",
            canteen_id=canteen.id,
        )
        return Response(
            {
                "id": str(admin_user.id),
                "email": admin_user.email,
                "full_name": admin_user.full_name,
                "role": admin_user.role,
                "canteen_id": str(admin_user.canteen_id),
                "must_change_password": admin_user.must_change_password,
            },
            status=status.HTTP_201_CREATED,
        )


class StudentStrikesListV1View(APIView):
    permission_classes = [IsUniAdmin]

    def get(self, request):
        tenant = verify_tenant_access(request.user, getattr(request, "tenant", None))
        qs = User.objects.filter(
            tenant=tenant,
            role__in=[UserRole.STUDENT, UserRole.TEACHER],
        ).order_by("-strike_count", "email")

        q = (request.GET.get("q") or "").strip()
        if q:
            qs = qs.filter(Q(email__icontains=q) | Q(full_name__icontains=q))
        if request.GET.get("suspended_only") == "true":
            qs = qs.filter(suspended_until__gt=dj_timezone.now())

        return Response(
            [
                {
                    "id": str(u.id),
                    "email": u.email,
                    "full_name": u.full_name,
                    "strike_count": u.strike_count,
                    "suspended_until": u.suspended_until.isoformat() if u.suspended_until else None,
                    "is_suspended": u.is_suspended,
                }
                for u in qs
            ],
            status=status.HTTP_200_OK,
        )


class ResetStudentStrikesV1View(APIView):
    permission_classes = [IsUniAdmin]

    @transaction.atomic
    def post(self, request, user_id: UUID):
        tenant = verify_tenant_access(request.user, getattr(request, "tenant", None))
        serializer = ResetStrikesSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        reason = serializer.validated_data["reason"].strip()

        target = User.objects.select_for_update().filter(id=user_id).first()
        if target is None:
            return Response({"detail": "User not found."}, status=status.HTTP_404_NOT_FOUND)
        if str(target.tenant_id) != str(tenant.id):
            raise TenantAccessDeniedException("Cannot reset strikes for a user in another tenant.")

        prev_count = target.strike_count
        target.strike_count = 0
        target.suspended_until = None
        target.save(update_fields=["strike_count", "suspended_until"])

        StrikeAudit.objects.create(
            tenant=tenant,
            student=target,
            actor=request.user,
            previous_strike_count=prev_count,
            new_strike_count=0,
            reason=reason,
        )
        AdminProvisioningAuditLog.objects.create(
            actor=request.user,
            target_user=target,
            tenant=tenant,
            assigned_role=target.role,
            action="STRIKES_RESET",
            details={"previous_strike_count": prev_count, "reason": reason},
        )
        return Response(
            {
                "user_id": str(target.id),
                "strike_count": 0,
                "suspended_until": None,
            },
            status=status.HTTP_200_OK,
        )


class AuditProvisioningV1View(APIView):
    permission_classes = [IsUniAdmin]

    def get(self, request):
        tenant = verify_tenant_access(request.user, getattr(request, "tenant", None))
        qs = AdminProvisioningAuditLog.objects.filter(tenant=tenant).select_related("actor", "target_user")
        action = (request.GET.get("action") or "").strip()
        if action:
            qs = qs.filter(action=action)
        return Response(
            _paginate_queryset(
                qs,
                request,
                lambda log: {
                    "id": str(log.id),
                    "actor_email": log.actor.email,
                    "target_email": log.target_user.email,
                    "assigned_role": log.assigned_role,
                    "action": log.action,
                    "canteen_id": str(log.canteen_id) if log.canteen_id else None,
                    "details": log.details,
                    "created_at": log.created_at.isoformat(),
                },
            ),
            status=status.HTTP_200_OK,
        )


class AuditStrikesV1View(APIView):
    permission_classes = [IsUniAdmin]

    def get(self, request):
        tenant = verify_tenant_access(request.user, getattr(request, "tenant", None))
        qs = StrikeAudit.objects.filter(tenant=tenant).select_related("actor", "student")
        student_id = (request.GET.get("student_id") or "").strip()
        if student_id:
            qs = qs.filter(student_id=student_id)
        return Response(
            _paginate_queryset(
                qs,
                request,
                lambda log: {
                    "id": str(log.id),
                    "student_id": str(log.student_id),
                    "student_email": log.student.email,
                    "actor_email": log.actor.email,
                    "previous_strike_count": log.previous_strike_count,
                    "new_strike_count": log.new_strike_count,
                    "reason": log.reason,
                    "created_at": log.created_at.isoformat(),
                },
            ),
            status=status.HTTP_200_OK,
        )


class AuditSecurityV1View(APIView):
    permission_classes = [IsUniAdmin]

    def get(self, request):
        tenant = verify_tenant_access(request.user, getattr(request, "tenant", None))
        try:
            sec_model = apps.get_model("orders", "OrderSecurityAuditLog")
        except LookupError:
            return Response(
                {"count": 0, "num_pages": 1, "page": 1, "results": []},
                status=status.HTTP_200_OK,
            )

        qs = sec_model.objects.filter(tenant=tenant)
        canteen_id = (request.GET.get("canteen_id") or "").strip()
        if canteen_id:
            qs = qs.filter(canteen_id=canteen_id)
        action_type = (request.GET.get("action_type") or "").strip()
        if action_type:
            qs = qs.filter(action_type=action_type)
        return Response(
            _paginate_queryset(
                qs,
                request,
                lambda log: {
                    "id": str(log.id),
                    "canteen_id": str(log.canteen_id),
                    "order_id": str(log.order_id) if log.order_id else None,
                    "action_type": log.action_type,
                    "details": log.details,
                    "created_at": log.created_at.isoformat(),
                },
            ),
            status=status.HTTP_200_OK,
        )
