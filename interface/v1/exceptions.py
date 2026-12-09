"""Consistent JSON error handling ({ error, code }) for /api/v1/ endpoints."""

from __future__ import annotations

import logging

from rest_framework import status
from rest_framework.exceptions import (
    AuthenticationFailed,
    NotAuthenticated,
    PermissionDenied,
    ValidationError,
)
from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_exception_handler

from domain.common.exceptions import DomainException

logger = logging.getLogger(__name__)


def v1_exception_handler(exc: Exception, context: dict) -> Response:
    """Map domain, DRF, and unexpected exceptions to { error, code } JSON."""
    if isinstance(exc, DomainException):
        body = {"error": exc.message, "code": exc.code, **exc.extra}
        return Response(body, status=exc.http_status)

    if isinstance(exc, (NotAuthenticated, AuthenticationFailed)):
        return Response(
            {"error": str(exc.detail), "code": "UNAUTHORIZED"},
            status=status.HTTP_401_UNAUTHORIZED,
        )

    if isinstance(exc, PermissionDenied):
        return Response(
            {"error": str(exc.detail), "code": "FORBIDDEN"},
            status=status.HTTP_403_FORBIDDEN,
        )

    if isinstance(exc, ValidationError):
        return Response(
            {"error": "Invalid request payload.", "code": "VALIDATION_ERROR", "details": exc.detail},
            status=status.HTTP_400_BAD_REQUEST,
        )

    drf_resp = drf_exception_handler(exc, context)
    if drf_resp is not None:
        detail = drf_resp.data.get("detail", "Request failed.") if isinstance(drf_resp.data, dict) else "Request failed."
        headers = (
            {"Retry-After": drf_resp.headers["Retry-After"]}
            if "Retry-After" in drf_resp.headers
            else None
        )
        return Response(
            {"error": str(detail), "code": f"HTTP_{drf_resp.status_code}"},
            status=drf_resp.status_code,
            headers=headers,
        )

    logger.exception("Unhandled error in /api/v1/ handler: %s", type(exc).__name__)
    return Response(
        {"error": "An unexpected internal error occurred.", "code": "INTERNAL_ERROR"},
        status=status.HTTP_500_INTERNAL_SERVER_ERROR,
    )
