# config/settings.py
import os
from datetime import timedelta
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from corsheaders.defaults import default_headers
from django.core.exceptions import ImproperlyConfigured
from django.core.management.utils import get_random_secret_key
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env.local")
load_dotenv(BASE_DIR / ".env")

DEBUG = os.getenv("DEBUG", "False").lower() == "true"

SECRET_KEY = os.getenv("SECRET_KEY")
if not SECRET_KEY:
    if DEBUG:
        SECRET_KEY = get_random_secret_key()
    else:
        raise ImproperlyConfigured("SECRET_KEY environment variable is required when DEBUG is False.")

ALLOWED_HOSTS = [
    host.strip()
    for host in os.getenv("ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")
    if host.strip()
]
_render_hostname = os.getenv("RENDER_EXTERNAL_HOSTNAME", "").strip()
if _render_hostname and _render_hostname not in ALLOWED_HOSTS:
    ALLOWED_HOSTS.append(_render_hostname)

CSRF_TRUSTED_ORIGINS = [
    origin.strip()
    for origin in os.getenv("CSRF_TRUSTED_ORIGINS", "").split(",")
    if origin.strip()
]
if _render_hostname:
    _render_origin = f"https://{_render_hostname}"
    if _render_origin not in CSRF_TRUSTED_ORIGINS:
        CSRF_TRUSTED_ORIGINS.append(_render_origin)

CORS_ALLOWED_ORIGINS = [
    origin.strip()
    for origin in os.getenv("CORS_ALLOWED_ORIGINS", "").split(",")
    if origin.strip()
]
if DEBUG:
    for _dev_origin in (
        "http://localhost:5173",
        "http://localhost:8081",
        "http://127.0.0.1:8081",
    ):
        if _dev_origin not in CORS_ALLOWED_ORIGINS:
            CORS_ALLOWED_ORIGINS.append(_dev_origin)
if "https://skiptray.com" not in CORS_ALLOWED_ORIGINS:
    CORS_ALLOWED_ORIGINS.append("https://skiptray.com")
CORS_ALLOWED_ORIGIN_REGEXES = [
    r"^https://[a-z0-9-]+\.skiptray\.com$",
    r"^https://[a-z0-9-]+\.vercel\.app$",
]
if DEBUG:
    CORS_ALLOWED_ORIGIN_REGEXES.extend(
        [
            r"^http://[a-z0-9-]+\.localhost:5173$",
            r"^http://192\.168\.\d{1,3}\.\d{1,3}:8081$",
        ]
    )
CORS_ALLOW_ALL_ORIGINS = False
CORS_ALLOW_HEADERS = [
    *default_headers,
    "x-tenant-slug",
]
CORS_PREFLIGHT_MAX_AGE = 86400

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    # Third-party
    "rest_framework",
    "rest_framework_simplejwt",
    "corsheaders",
    # SkipTray Modules
    "infrastructure",
]

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "config.security.SecurityHeadersMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

def _build_database_config() -> dict:
    database_url = os.getenv("DATABASE_URL", "").strip()
    if not database_url:
        return {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
        }
    parsed = urlparse(database_url)
    if parsed.scheme not in {"postgres", "postgresql"}:
        raise ImproperlyConfigured("DATABASE_URL must use postgres:// or postgresql:// scheme.")
    raw_conn_max_age = os.getenv("DB_CONN_MAX_AGE", "").strip()
    if raw_conn_max_age:
        try:
            conn_max_age = int(raw_conn_max_age)
        except ValueError as exc:
            raise ImproperlyConfigured("DB_CONN_MAX_AGE must be a valid integer (0 for pooler).") from exc
        if conn_max_age != 0:
            raise ImproperlyConfigured(
                "DB_CONN_MAX_AGE must be 0 when using Supabase PostgreSQL connection pooler."
            )
    query = parse_qs(parsed.query)
    options = {k: v[-1] for k, v in query.items() if v}
    if "sslmode" not in options and parsed.hostname not in {"localhost", "127.0.0.1"}:
        options["sslmode"] = "require"
    return {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": unquote(parsed.path.lstrip("/")),
        "USER": unquote(parsed.username or ""),
        "PASSWORD": unquote(parsed.password or ""),
        "HOST": parsed.hostname or "",
        "PORT": str(parsed.port or 5432),
        "CONN_MAX_AGE": 0,
        "DISABLE_SERVER_SIDE_CURSORS": True,
        "OPTIONS": options,
    }


def _build_caches_config() -> dict:
    db_cache_table = os.getenv("DATABASE_CACHE_TABLE", "").strip()
    if db_cache_table:
        return {
            "default": {
                "BACKEND": "django.core.cache.backends.db.DatabaseCache",
                "LOCATION": db_cache_table,
                "KEY_PREFIX": "skiptray",
            }
        }
    return {
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": "skiptray-local-cache",
            "KEY_PREFIX": "skiptray",
        }
    }


DATABASES = {
    "default": _build_database_config(),
}

CACHES = _build_caches_config()

SUPABASE_URL = os.getenv("SUPABASE_URL", "").rstrip("/")
SUPABASE_SERVICE_ROLE_KEY = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")
SUPABASE_JWT_SECRET = os.getenv("SUPABASE_JWT_SECRET", "")
OTP_HMAC_SECRET = os.getenv("OTP_HMAC_SECRET", "") or SECRET_KEY

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "Asia/Kolkata"
USE_I18N = True
USE_TZ = True

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": (
        "rest_framework_simplejwt.authentication.JWTAuthentication",
    ),
    "DEFAULT_PERMISSION_CLASSES": (
        "rest_framework.permissions.IsAuthenticated",
    ),
    "DEFAULT_THROTTLE_CLASSES": (
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
        "rest_framework.throttling.ScopedRateThrottle",
    ),
    "DEFAULT_THROTTLE_RATES": {
        "anon": "30/minute",
        "user": "120/minute",
        "login": "5/minute",
        "register": "5/minute",
        "payment": "10/minute",
        "pickup_verify": "10/minute",
    },
    "EXCEPTION_HANDLER": "config.security.global_exception_handler",
}

SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=30),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=7),
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": False,
    "AUTH_HEADER_TYPES": ("Bearer",),
    "USER_ID_FIELD": "id",
    "USER_ID_CLAIM": "user_id",
}

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedStaticFilesStorage",
    },
}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

ZOHO_PAY_CLIENT_ID = os.getenv("ZOHO_PAY_CLIENT_ID", "").strip()
ZOHO_PAY_CLIENT_SECRET = os.getenv("ZOHO_PAY_CLIENT_SECRET", "").strip()
ZOHO_PAY_REFRESH_TOKEN = os.getenv("ZOHO_PAY_REFRESH_TOKEN", "").strip()
ZOHO_PAY_ACCOUNT_ID = os.getenv("ZOHO_PAY_ACCOUNT_ID", "").strip()
PAYMENT_WEBHOOK_SECRET = (os.getenv("PAYMENT_WEBHOOK_SECRET") or "").strip()
if not PAYMENT_WEBHOOK_SECRET and not DEBUG:
    raise ImproperlyConfigured(
        "PAYMENT_WEBHOOK_SECRET environment variable is required when DEBUG is False."
    )
ZOHO_PAY_BASE_URL = (
    os.getenv("ZOHO_PAY_BASE_URL", "").strip() or "https://payments.zoho.in/api/v1"
).rstrip("/")

_raw_hold_ttl_seconds = os.getenv("PAYMENT_HOLD_TTL_SECONDS", "").strip()
try:
    PAYMENT_HOLD_TTL_SECONDS = int(_raw_hold_ttl_seconds) if _raw_hold_ttl_seconds else 300
except ValueError as exc:
    raise ImproperlyConfigured("PAYMENT_HOLD_TTL_SECONDS must be a valid integer.") from exc
if PAYMENT_HOLD_TTL_SECONDS <= 0:
    raise ImproperlyConfigured("PAYMENT_HOLD_TTL_SECONDS must be greater than zero.")

if not DEBUG:
    SECURE_SSL_REDIRECT = True
    SECURE_REDIRECT_EXEMPT = [r"^healthz/?$", r"^api/v1/health/?$"]
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = 31536000
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
