from uuid import UUID
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from accounts.models import UserRole
from canteens.permissions import IsCanteenAdminOrUniAdmin, IsSuperAdmin, IsUniAdmin
from canteens.serializers import (
    AssignCanteenAdminSerializer,
    AssignedAdminSummarySerializer,
    CanteenAdminAuditLogSerializer,
    CanteenSerializer,
    CreateCanteenSerializer,
    CreateUniversityTenantSerializer,
    TenantDetailSerializer,
    ToggleCanteenStatusSerializer,
    UpdateCanteenSerializer,
    UpdateTenantBrandingSerializer,
)
from canteens.services import (
    assign_canteen_admin,
    create_canteen,
    create_university_tenant,
    get_canteen_detail,
    list_active_tenant_canteens,
    toggle_canteen_open_status,
    update_canteen_details,
    update_tenant_branding,
)
from tenants.models import Tenant


class CreateUniversityTenantView(APIView):
    permission_classes = [IsSuperAdmin]

    def post(self, request):
        serializer = CreateUniversityTenantSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        tenant = create_university_tenant(
            actor=request.user,
            **serializer.validated_data,
        )
        return Response(
            TenantDetailSerializer(tenant).data,
            status=status.HTTP_201_CREATED,
        )


class TenantBrandingView(APIView):
    permission_classes = [IsSuperAdmin | IsUniAdmin]

    def patch(self, request):
        serializer = UpdateTenantBrandingSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        explicit_slug = data.pop("tenant_slug", None)

        tenant = getattr(request, "tenant", None)
        if tenant is None:
            if explicit_slug:
                tenant = Tenant.objects.filter(
                    slug=explicit_slug.lower().strip(),
                    is_active=True,
                ).first()
            elif request.user.role == UserRole.UNI_ADMIN:
                tenant = request.user.tenant

        branding_data = update_tenant_branding(
            actor=request.user,
            tenant=tenant,
            **data,
        )
        return Response(branding_data, status=status.HTTP_200_OK)


class CanteenListCreateView(APIView):
    def get_permissions(self):
        if self.request.method == "POST":
            return [IsUniAdmin()]
        return [IsAuthenticated()]

    def get(self, request):
        canteens = list_active_tenant_canteens(request=request)[:100]
        return Response(
            CanteenSerializer(canteens, many=True).data,
            status=status.HTTP_200_OK,
        )

    def post(self, request):
        serializer = CreateCanteenSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        canteen = create_canteen(
            actor=request.user,
            request=request,
            **serializer.validated_data,
        )
        return Response(
            CanteenSerializer(canteen).data,
            status=status.HTTP_201_CREATED,
        )


class CanteenDetailUpdateView(APIView):
    def get_permissions(self):
        if self.request.method == "PATCH":
            return [IsCanteenAdminOrUniAdmin()]
        return [IsAuthenticated()]

    def get(self, request, canteen_id: UUID):
        canteen = get_canteen_detail(request=request, canteen_id=canteen_id)
        return Response(
            CanteenSerializer(canteen).data,
            status=status.HTTP_200_OK,
        )

    def patch(self, request, canteen_id: UUID):
        serializer = UpdateCanteenSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)

        canteen = update_canteen_details(
            actor=request.user,
            canteen_id=canteen_id,
            **serializer.validated_data,
        )
        return Response(
            CanteenSerializer(canteen).data,
            status=status.HTTP_200_OK,
        )


class CanteenStatusToggleView(APIView):
    permission_classes = [IsCanteenAdminOrUniAdmin]

    def patch(self, request, canteen_id: UUID):
        serializer = ToggleCanteenStatusSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        canteen = toggle_canteen_open_status(
            actor=request.user,
            canteen_id=canteen_id,
            is_open=serializer.validated_data["is_open"],
        )
        return Response(
            CanteenSerializer(canteen).data,
            status=status.HTTP_200_OK,
        )


class AssignCanteenAdminView(APIView):
    permission_classes = [IsUniAdmin]

    def post(self, request, canteen_id: UUID):
        serializer = AssignCanteenAdminSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        target_user, audit_log = assign_canteen_admin(
            actor=request.user,
            target_user_id=serializer.validated_data["target_user_id"],
            canteen_id=canteen_id,
        )
        return Response(
            {
                "user": AssignedAdminSummarySerializer(target_user).data,
                "audit_log": CanteenAdminAuditLogSerializer(audit_log).data,
            },
            status=status.HTTP_200_OK,
        )
