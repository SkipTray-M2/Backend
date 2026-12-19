"""Mobile authentication and token refresh use cases with authoritative Guest expiry checks."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Callable
from uuid import UUID

from application.ports import (
    AccountRepository,
    SupabaseAuthGateway,
    SupabaseSessionAuthGateway,
    TenantRepository,
)
from domain.accounts.policies import (
    CONSUMER_ROLES,
    SUPER_ADMIN_ROLE,
    ensure_guest_not_expired,
)
from domain.common.exceptions import (
    GuestExpiredException,
    TenantSuspendedException,
    UnauthorizedDomainException,
    ValidationDomainException,
)


def _normalize_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _extract_auth_user_id(auth_payload: dict[str, Any]) -> UUID:
    raw_user = auth_payload.get("user")
    raw_id = raw_user.get("id") if isinstance(raw_user, dict) else auth_payload.get("user_id")
    try:
        return UUID(str(raw_id))
    except (TypeError, ValueError) as exc:
        raise UnauthorizedDomainException("Unable to verify user identity from session payload.") from exc


def _build_session_response(
    *,
    auth_payload: dict[str, Any],
    profile: dict[str, Any],
    email: str | None,
) -> dict[str, Any]:
    return {
        "access_token": auth_payload.get("access_token"),
        "refresh_token": auth_payload.get("refresh_token"),
        "token_type": auth_payload.get("token_type", "bearer"),
        "expires_in": auth_payload.get("expires_in"),
        "user": {
            "id": profile["id"],
            "email": email,
            "name": profile["name"],
            "role": profile["role"],
            "tenant_id": profile.get("tenant_id"),
            "canteen_id": profile.get("canteen_id"),
            "must_change_password": profile.get("must_change_password", False),
            "guest_expires_at": profile.get("guest_expires_at"),
        },
    }


class _SessionPolicyVerifier:
    """Shared profile, tenant, suspension, and Guest expiry enforcement helper."""

    def __init__(
        self,
        *,
        account_repo: AccountRepository,
        tenant_repo: TenantRepository,
        auth_gateway: SupabaseAuthGateway,
        clock: Callable[[], datetime],
    ) -> None:
        self._account_repo = account_repo
        self._tenant_repo = tenant_repo
        self._auth_gateway = auth_gateway
        self._clock = clock

    def verify_active_profile(self, user_id: UUID) -> dict[str, Any]:
        profile = self._account_repo.get_profile(user_id)
        if profile is None:
            raise UnauthorizedDomainException("User profile not found.")

        now_utc = _normalize_utc(self._clock())
        role = profile.get("role")
        suspended_until = profile.get("suspended_until")
        if role not in CONSUMER_ROLES and suspended_until is not None:
            if _normalize_utc(suspended_until) > now_utc:
                raise UnauthorizedDomainException("Account is currently suspended.")

        tenant_id = profile.get("tenant_id")
        if role != SUPER_ADMIN_ROLE and tenant_id is not None:
            tenant = self._tenant_repo.get_by_id(tenant_id)
            if tenant is None:
                raise UnauthorizedDomainException("University tenant not found.")
            if not tenant.get("is_active", True):
                raise TenantSuspendedException()

        try:
            ensure_guest_not_expired(
                role=role,
                guest_expires_at=profile.get("guest_expires_at"),
                now_utc=now_utc,
            )
        except GuestExpiredException:
            try:
                self._auth_gateway.revoke_sessions_for_users([user_id])
            except Exception:
                pass
            raise

        return profile


@dataclass(frozen=True)
class MobileLoginCommand:
    email: str
    password: str
    ip_address: str | None = None


class MobileLoginUseCase:
    """Authenticate email/password via Supabase Auth while enforcing Guest expiry and tenant status."""

    def __init__(
        self,
        account_repo: AccountRepository,
        tenant_repo: TenantRepository,
        auth_gateway: SupabaseAuthGateway,
        session_gateway: SupabaseSessionAuthGateway,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._session_gateway = session_gateway
        self._verifier = _SessionPolicyVerifier(
            account_repo=account_repo,
            tenant_repo=tenant_repo,
            auth_gateway=auth_gateway,
            clock=clock or (lambda: datetime.now(UTC)),
        )

    def execute(self, cmd: MobileLoginCommand) -> dict[str, Any]:
        cleaned_email = (cmd.email or "").strip().lower()
        if not cleaned_email or not cmd.password:
            raise ValidationDomainException(
                "Email and password are required.",
                code="CREDENTIALS_REQUIRED",
            )

        auth_payload = self._session_gateway.sign_in_with_password(
            email=cleaned_email,
            password=cmd.password,
        )
        user_id = _extract_auth_user_id(auth_payload)
        profile = self._verifier.verify_active_profile(user_id)
        auth_user = auth_payload.get("user") if isinstance(auth_payload.get("user"), dict) else {}
        return _build_session_response(
            auth_payload=auth_payload,
            profile=profile,
            email=auth_user.get("email") or cleaned_email,
        )


@dataclass(frozen=True)
class RefreshTokenCommand:
    refresh_token: str
    ip_address: str | None = None


class RefreshTokenUseCase:
    """Refresh session tokens while blocking and revoking expired Guest accounts."""

    def __init__(
        self,
        account_repo: AccountRepository,
        tenant_repo: TenantRepository,
        auth_gateway: SupabaseAuthGateway,
        session_gateway: SupabaseSessionAuthGateway,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._session_gateway = session_gateway
        self._verifier = _SessionPolicyVerifier(
            account_repo=account_repo,
            tenant_repo=tenant_repo,
            auth_gateway=auth_gateway,
            clock=clock or (lambda: datetime.now(UTC)),
        )

    def execute(self, cmd: RefreshTokenCommand) -> dict[str, Any]:
        token = (cmd.refresh_token or "").strip()
        if not token:
            raise ValidationDomainException(
                "refresh_token is required.",
                code="REFRESH_TOKEN_REQUIRED",
            )

        auth_payload = self._session_gateway.refresh_session(refresh_token=token)
        user_id = _extract_auth_user_id(auth_payload)
        profile = self._verifier.verify_active_profile(user_id)
        auth_user = auth_payload.get("user") if isinstance(auth_payload.get("user"), dict) else {}
        return _build_session_response(
            auth_payload=auth_payload,
            profile=profile,
            email=auth_user.get("email"),
        )
