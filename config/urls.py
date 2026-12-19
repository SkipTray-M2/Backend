from django.contrib import admin
from django.http import JsonResponse
from django.urls import include, path, re_path
from django.views.decorators.http import require_http_methods

from config.security import robots_txt_view, sitemap_xml_view

handler404 = "config.security.json_404_handler"
handler500 = "config.security.json_500_handler"


def root_health_view(request):
    return JsonResponse(
        {
            "service": "SkipTray V2 Backend",
            "status": "ok",
            "api_prefix": "/api/v1/",
        }
    )


@require_http_methods(["GET", "HEAD"])
def healthz_view(_request):
    """Lightweight unauthenticated health probe for Google Cloud Run."""
    return JsonResponse({"status": "ok"})


urlpatterns = [
    path("", root_health_view, name="root-health"),
    re_path(r"^healthz/?$", healthz_view, name="healthz"),
    path("robots.txt", robots_txt_view, name="robots-txt"),
    path("sitemap.xml", sitemap_xml_view, name="sitemap-xml"),
    path("admin/", admin.site.urls),
    path("api/v1/", include(("interface.v1.urls", "v1"), namespace="v1")),
]