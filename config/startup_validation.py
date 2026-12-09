"""Fail-fast startup environment and infrastructure configuration validator."""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Mapping
from urllib.parse import urlparse

from django.conf import settings as django_settings
from django.core.exceptions import ImproperlyConfigured

logger = logging.getLogger(__name__)

_RATE_PATTERN = re.compile(r"^\s*([1-9]\d*)\s*/\s*(s|sec|second|seconds|m|min|minute|minutes|h|hour|hours|d|day|days)\s*$", re.IGNORECASE)
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})

REQUIRED_SUPABASE_VARS: tuple[str, ...] = (
    "SUPABASE_URL",
    "SUPABASE_SERVICE_ROLE_KEY",
    "SUPABASE_JWT_SECRET",
)

REQUIRED_ZOHO_SECRET_VARS: tuple[str, ...] = (
    "ZOHO_PAY_CLIENT_ID",
    "ZOHO_PAY_CLIENT_SECRET",
    "ZOHO_PAY_REFRESH_TOKEN",
    "ZOHO_PAY_ACCOUNT_ID",
    "ZOHO_PAY_WEBHOOK_SECRET",
)

RATE_ENV_VARS: tuple[str, ...] = (
    "PAYMENT_INTENT_USER_RATE",
    "PAYMENT_INTENT_IP_RATE",
    "ZOHO_WEBHOOK_IP_RATE",
)


def parse_and_validate_rate(rate_value: str, *, var_name: str) -> str:
    """Validate DRF rate string format '<positive_int>/<period>' without logging values."""
    match = _RATE_PATTERN.match(rate_value or "")
    if not match:
        raise ImproperlyConfigured(
            f"Invalid rate limit format for environment variable: {var_name}"
        )
    count = int(match.group(1))
    period = match.group(2).lower()
    return f"{count}/{period[0]}" if period[0] in {"s", "m", "h", "d"} else rate_value.strip()


def _validate_http_url(
    raw_url: str,
    *,
    var_name: str,
    require_https_for_remote: bool = True,
) -> str | None:
    parsed = urlparse(raw_url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or not host:
        return f"Invalid URL format for environment variable: {var_name}"
    if require_https_for_remote and parsed.scheme != "https" and host not in _LOCAL_HOSTS:
        return f"Environment variable must use https:// for remote hosts: {var_name}"
    return None


def _validate_postgres_url(raw_url: str, *, var_name: str) -> str | None:
    parsed = urlparse(raw_url)
    db_name = parsed.path.lstrip("/").strip()
    if parsed.scheme not in {"postgres", "postgresql"} or not parsed.hostname or not db_name:
        return f"Invalid PostgreSQL URL format for environment variable: {var_name}"
    return None


def _validate_redis_url(raw_url: str, *, var_name: str) -> str | None:
    parsed = urlparse(raw_url)
    if parsed.scheme in {"redis", "rediss"}:
        if not parsed.hostname:
            return f"Invalid Redis URL host for environment variable: {var_name}"
        return None
    if parsed.scheme == "unix":
        if not parsed.path:
            return f"Invalid Redis unix socket path for environment variable: {var_name}"
        return None
    return f"Invalid Redis URL scheme for environment variable: {var_name}"


def validate_startup_configuration(
    *,
    force: bool = False,
    env: Mapping[str, str] | None = None,
) -> None:
    """
    Validate mandatory production environment variables, pooler settings, and rate config.

    Never includes secret values or credentials in raised exceptions or logs.
    Runs during WSGI/ASGI startup when DEBUG is False (or when force=True in tests).
    """
    environ = env if env is not None else os.environ
    is_debug = (
        environ.get("DEBUG", "False").strip().lower() == "true"
        if env is not None
        else bool(getattr(django_settings, "DEBUG", False))
    )
    if is_debug and not force:
        return

    errors: list[str] = []

    def require_non_empty(name: str) -> str:
        raw = environ.get(name)
        cleaned = (raw or "").strip()
        if not cleaned:
            if name in environ:
                errors.append(f"Empty or whitespace-only required environment variable: {name}")
            else:
                errors.append(f"Missing required environment variable: {name}")
            return ""
        return cleaned

    # Core Django & PostgreSQL pooler configuration
    require_non_empty("SECRET_KEY")
    db_url = require_non_empty("DATABASE_URL")
    if db_url:
        err = _validate_postgres_url(db_url, var_name="DATABASE_URL")
        if err:
            errors.append(err)

    raw_conn_max_age = (environ.get("DB_CONN_MAX_AGE") or "").strip()
    if raw_conn_max_age:
        try:
            if int(raw_conn_max_age) != 0:
                errors.append("DB_CONN_MAX_AGE must be 0 for PostgreSQL connection pooler compatibility.")
        except ValueError:
            errors.append("Invalid integer value for environment variable: DB_CONN_MAX_AGE")

    # Mandatory Supabase configuration
    supabase_url = require_non_empty("SUPABASE_URL")
    if supabase_url:
        err = _validate_http_url(supabase_url, var_name="SUPABASE_URL")
        if err:
            errors.append(err)
    require_non_empty("SUPABASE_SERVICE_ROLE_KEY")
    require_non_empty("SUPABASE_JWT_SECRET")

    # Mandatory Zoho Payments configuration
    for var_name in REQUIRED_ZOHO_SECRET_VARS:
        require_non_empty(var_name)

    if "ZOHO_PAY_BASE_URL" in environ:
        zoho_base_url = require_non_empty("ZOHO_PAY_BASE_URL")
    else:
        zoho_base_url = "https://payments.zoho.in/api/v1"
    if zoho_base_url:
        err = _validate_http_url(zoho_base_url, var_name="ZOHO_PAY_BASE_URL")
        if err:
            errors.append(err)

    raw_oauth_url = (environ.get("ZOHO_PAY_OAUTH_URL") or "").strip()
    if raw_oauth_url:
        err = _validate_http_url(raw_oauth_url, var_name="ZOHO_PAY_OAUTH_URL")
        if err:
            errors.append(err)

    # Proxy & rate-limit settings
    raw_num_proxies = (environ.get("NUM_PROXIES") or "").strip()
    if raw_num_proxies:
        try:
            if int(raw_num_proxies) < 0:
                errors.append("NUM_PROXIES must be a non-negative integer.")
        except ValueError:
            errors.append("Invalid integer value for environment variable: NUM_PROXIES")

    for rate_var in RATE_ENV_VARS:
        raw_rate = (environ.get(rate_var) or "").strip()
        if raw_rate:
            try:
                parse_and_validate_rate(raw_rate, var_name=rate_var)
            except ImproperlyConfigured as exc:
                errors.append(str(exc))

    redis_var = "REDIS_URL" if "REDIS_URL" in environ else ("CACHE_URL" if "CACHE_URL" in environ else "")
    redis_url = (environ.get(redis_var) or "").strip() if redis_var else ""
    if redis_url:
        err = _validate_redis_url(redis_url, var_name=redis_var)
        if err:
            errors.append(err)

    # Verify live Django DB alias pooler settings when validating against active settings
    if env is None and django_settings.configured:
        default_db = django_settings.DATABASES.get("default", {})
        if default_db.get("ENGINE") != "django.db.backends.postgresql":
            errors.append("Production default database engine must be postgresql.")
        else:
            if default_db.get("CONN_MAX_AGE") != 0:
                errors.append("Production DATABASES['default']['CONN_MAX_AGE'] must be 0.")
            if default_db.get("DISABLE_SERVER_SIDE_CURSORS") is not True:
                errors.append(
                    "Production DATABASES['default']['DISABLE_SERVER_SIDE_CURSORS'] must be True."
                )

    if errors:
        message = "Startup configuration validation failed:\n" + "\n".join(
            f"- {err}" for err in errors
        )
        logger.critical(message)
        raise ImproperlyConfigured(message)

    db_cache_table = (environ.get("DATABASE_CACHE_TABLE") or "").strip()
    if not redis_url and not db_cache_table:
        logger.warning(
            "Shared cache backend (REDIS_URL) is not configured; rate-limit counters "
            "fall back to per-instance local memory."
        )
