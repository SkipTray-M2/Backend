"""Global security headers and unhandled exception handling for SkipTray Backend."""

from __future__ import annotations

import logging

from django.http import HttpResponse, JsonResponse
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_exception_handler

from domain.common.exceptions import DomainException

logger = logging.getLogger(__name__)


def global_exception_handler(exc: Exception, context: dict) -> Response:
    """Ensure unhandled exceptions return safe JSON { error, code } instead of raw 500 HTML."""
    if isinstance(exc, DomainException):
        return Response({"error": exc.message, "code": exc.code, **exc.extra}, status=exc.http_status)

    response = drf_exception_handler(exc, context)
    if response is not None:
        return response

    logger.exception("Unhandled API exception: %s", type(exc).__name__)
    return Response(
        {"error": "An unexpected internal error occurred.", "code": "INTERNAL_ERROR"},
        status=status.HTTP_500_INTERNAL_SERVER_ERROR,
    )


class SecurityHeadersMiddleware:
    """Attach baseline CSP and Permissions-Policy headers to all HTTP responses."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if not request.path.startswith("/admin/"):
            response.setdefault("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
        response.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        return response


def robots_txt_view(_request) -> HttpResponse:
    return HttpResponse(
        "User-agent: *\nDisallow: /api/\nDisallow: /admin/\n",
        content_type="text/plain",
    )


def sitemap_xml_view(_request) -> HttpResponse:
    return HttpResponse(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"></urlset>\n',
        content_type="application/xml",
    )


def json_404_handler(_request, _exception=None) -> JsonResponse:
    return JsonResponse({"error": "Not found.", "code": "NOT_FOUND"}, status=404)


def json_500_handler(_request) -> JsonResponse:
    return JsonResponse(
        {"error": "An unexpected internal error occurred.", "code": "INTERNAL_ERROR"},
        status=500,
    )
