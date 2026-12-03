from rest_framework.views import APIView

from infrastructure.auth.authentication import SupabaseJWTAuthentication
from infrastructure.auth.permissions import IsCanteenAdmin
from interface.v1.exceptions import v1_exception_handler


class CanteenAdminAPIView(APIView):
    """Shared base APIView for PRD 3B endpoints with Supabase JWT, IsCanteenAdmin, and v1 errors."""

    authentication_classes = [SupabaseJWTAuthentication]
    permission_classes = [IsCanteenAdmin]

    def get_exception_handler(self):
        return v1_exception_handler
