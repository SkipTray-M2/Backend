"""Supabase JWT authentication verifying RS256/ES256 JWKS or HS256 secret."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
import json
import logging
from uuid import UUID

from django.conf import settings
from django.utils import timezone
import jwt
from jwt import PyJWKClient
from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed

from domain.accounts.policies import CONSUMER_ROLES, SUPER_ADMIN_ROLE, ensure_guest_not_expired
from domain.common.exceptions import TenantSuspendedException, UpstreamAuthException
from infrastructure.persistence.models import PublicProfile, PublicTenant

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AuthenticatedSupabaseUser:
    id: UUID
    email: str | None
    name: str
    role: str
    tenant_id: UUID | None
    canteen_id: UUID | None
    must_change_password: bool
    phone_number: str | None = None
    guest_expires_at: datetime | None = None

    @property
    def is_authenticated(self) -> bool:
        return True

    @property
    def pk(self) -> UUID:
        return self.id


@lru_cache(maxsize=4)
def _get_jwk_client(jwks_url: str) -> PyJWKClient:
    return PyJWKClient(jwks_url, cache_keys=True, lifespan=300)


class SupabaseJWTAuthentication(BaseAuthentication):
    """Authenticates Bearer Supabase access JWTs against public.profiles."""

    def authenticate(self, request):
        auth_header = request.headers.get("Authorization", "")
        if not auth_header:
            return None

        parts = auth_header.split()
        if len(parts) != 2 or parts[0].lower() != "bearer":
            raise AuthenticationFailed("Invalid Authorization header format.")

        token = parts[1]
        claims = self._decode_supabase_jwt(token)

        sub = claims.get("sub")
        try:
            user_id = UUID(str(sub))
        except (TypeError, ValueError) as exc:
            raise AuthenticationFailed("Invalid token subject.") from exc

        profile = PublicProfile.objects.filter(id=user_id).first()
        if profile is None:
            raise AuthenticationFailed("User profile not found.")

        if (
            profile.role not in CONSUMER_ROLES
            and profile.suspended_until
            and profile.suspended_until > timezone.now()
        ):
            raise AuthenticationFailed("Account is currently suspended.")

        if profile.role != SUPER_ADMIN_ROLE and profile.tenant_id is not None:
            tenant = PublicTenant.objects.filter(id=profile.tenant_id).first()
            if tenant is None:
                raise AuthenticationFailed("University tenant not found.")
            if not tenant.is_active:
                raise TenantSuspendedException()

        ensure_guest_not_expired(
            role=profile.role,
            guest_expires_at=profile.guest_expires_at,
            now_utc=timezone.now(),
        )

        user = AuthenticatedSupabaseUser(
            id=profile.id,
            email=claims.get("email"),
            name=profile.name,
            role=profile.role,
            tenant_id=profile.tenant_id,
            canteen_id=profile.canteen_id,
            must_change_password=profile.must_change_password,
            phone_number=profile.phone_number,
            guest_expires_at=profile.guest_expires_at,
        )
        return (user, claims)

    def _decode_supabase_jwt(self, token: str) -> dict:
        try:
            header = jwt.get_unverified_header(token)
        except jwt.InvalidTokenError as exc:
            raise AuthenticationFailed("Malformed authentication token.") from exc

        alg = header.get("alg", "")
        jwt_secret = getattr(settings, "SUPABASE_JWT_SECRET", "")
        supabase_url = getattr(settings, "SUPABASE_URL", "")
        decode_kwargs = {"audience": "authenticated", "leeway": 60}
        if supabase_url:
            decode_kwargs["issuer"] = f"{supabase_url}/auth/v1"

        try:
            if alg == "HS256":
                if not jwt_secret:
                    raise AuthenticationFailed("JWT verification is not configured.")
                return jwt.decode(
                    token,
                    jwt_secret,
                    algorithms=["HS256"],
                    **decode_kwargs,
                )

            if alg in {"RS256", "ES256"}:
                if not supabase_url:
                    raise AuthenticationFailed("JWKS verification is not configured.")
                jwks_url = f"{supabase_url}/auth/v1/.well-known/jwks.json"
                signing_key = _get_jwk_client(jwks_url).get_signing_key_from_jwt(token)
                return jwt.decode(
                    token,
                    signing_key.key,
                    algorithms=[alg],
                    **decode_kwargs,
                )

            raise AuthenticationFailed("Unsupported JWT algorithm.")
        except jwt.ExpiredSignatureError as exc:
            raise AuthenticationFailed("Authentication token has expired.") from exc
        except (
            jwt.PyJWKClientConnectionError,
            jwt.PyJWKSetError,
            json.JSONDecodeError,
        ) as exc:
            logger.warning("Supabase JWKS retrieval failed: %s", type(exc).__name__)
            raise UpstreamAuthException(
                "Failed to verify authentication token with identity provider."
            ) from exc
        except jwt.PyJWKClientError as exc:
            logger.warning("Supabase JWKS key lookup failed: %s", type(exc).__name__)
            raise AuthenticationFailed("Invalid authentication token.") from exc
        except jwt.InvalidTokenError as exc:
            logger.warning("Supabase JWT validation failed: %s", type(exc).__name__)
            raise AuthenticationFailed("Invalid authentication token.") from exc
