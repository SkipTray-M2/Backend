"""Supabase GoTrue Admin API client and session revocation adapter."""

from __future__ import annotations

import json
import logging
import os
from urllib import error as urllib_error
from urllib import request as urllib_request
from uuid import UUID

from django.conf import settings
from django.db import connection

from domain.common.exceptions import (
    EmailExistsException,
    UnauthorizedDomainException,
    UpstreamAuthException,
)

logger = logging.getLogger(__name__)


class SupabaseAdminClient:
    """Server-side client for Supabase Auth Admin operations."""

    def __init__(
        self,
        *,
        supabase_url: str | None = None,
        service_role_key: str | None = None,
        anon_key: str | None = None,
    ) -> None:
        self._base_url = (supabase_url if supabase_url is not None else getattr(settings, "SUPABASE_URL", "")).rstrip("/")
        self._service_role_key = (
            service_role_key
            if service_role_key is not None
            else getattr(settings, "SUPABASE_SERVICE_ROLE_KEY", "")
        )
        self._auth_api_key = (
            anon_key
            if anon_key is not None
            else (
                getattr(settings, "SUPABASE_ANON_KEY", "")
                or os.getenv("SUPABASE_ANON_KEY", "")
                or self._service_role_key
            )
        )

    def create_user(self, *, email: str, password: str, name: str) -> UUID:
        if not self._base_url or not self._service_role_key:
            raise UpstreamAuthException("Supabase Admin credentials are not configured.")

        url = f"{self._base_url}/auth/v1/admin/users"
        payload = json.dumps(
            {
                "email": email,
                "password": password,
                "email_confirm": True,
                "user_metadata": {"name": name},
            }
        ).encode("utf-8")

        req = urllib_request.Request(
            url,
            data=payload,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "apikey": self._service_role_key,
                "Authorization": f"Bearer {self._service_role_key}",
            },
        )
        try:
            with urllib_request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return UUID(str(data["id"]))
        except urllib_error.HTTPError as exc:
            body_text = exc.read().decode("utf-8", errors="replace")
            lowered = body_text.lower()
            if exc.code == 409 or (
                exc.code == 422
                and ("already" in lowered or "email_exists" in lowered or "exists" in lowered)
            ):
                raise EmailExistsException(email) from exc
            logger.error("Supabase Admin create_user failed with HTTP %s", exc.code)
            raise UpstreamAuthException("Failed to create Supabase Auth account.") from exc
        except Exception as exc:
            logger.error("Supabase Admin create_user error: %s", type(exc).__name__)
            raise UpstreamAuthException("Failed to communicate with Supabase Auth.") from exc

    def update_user_password(self, *, user_id: UUID, new_password: str) -> None:
        if not self._base_url or not self._service_role_key:
            raise UpstreamAuthException("Supabase Admin credentials are not configured.")

        url = f"{self._base_url}/auth/v1/admin/users/{user_id}"
        payload = json.dumps({"password": new_password}).encode("utf-8")

        req = urllib_request.Request(
            url,
            data=payload,
            method="PUT",
            headers={
                "Content-Type": "application/json",
                "apikey": self._service_role_key,
                "Authorization": f"Bearer {self._service_role_key}",
            },
        )
        try:
            with urllib_request.urlopen(req, timeout=10):
                return
        except urllib_error.HTTPError as exc:
            logger.error("Supabase Admin update_user_password failed with HTTP %s", exc.code)
            raise UpstreamAuthException("Failed to update user password in Supabase Auth.") from exc
        except Exception as exc:
            logger.error("Supabase Admin update_user_password error: %s", type(exc).__name__)
            raise UpstreamAuthException("Failed to communicate with Supabase Auth.") from exc

    def delete_user(self, user_id: UUID) -> None:
        if not self._base_url or not self._service_role_key:
            return

        url = f"{self._base_url}/auth/v1/admin/users/{user_id}"
        req = urllib_request.Request(
            url,
            method="DELETE",
            headers={
                "apikey": self._service_role_key,
                "Authorization": f"Bearer {self._service_role_key}",
            },
        )
        try:
            with urllib_request.urlopen(req, timeout=10):
                return
        except urllib_error.HTTPError as exc:
            if exc.code == 404:
                return
            logger.warning("Supabase Admin delete_user failed for %s with HTTP %s", user_id, exc.code)
            raise UpstreamAuthException("Failed to delete user in Supabase Auth.") from exc
        except Exception as exc:
            logger.warning("Supabase Admin delete_user failed for %s: %s", user_id, type(exc).__name__)
            raise UpstreamAuthException("Failed to delete user in Supabase Auth.") from exc

    def revoke_sessions_for_users(self, user_ids: list[UUID]) -> None:
        """Delete active refresh tokens and sessions in Supabase auth schema on PostgreSQL."""
        if not user_ids:
            return
        if connection.vendor != "postgresql":
            logger.info("Skipping auth.sessions revocation on non-PostgreSQL backend (%s).", connection.vendor)
            return

        str_ids = [str(uid) for uid in user_ids]
        with connection.cursor() as cursor:
            cursor.execute(
                """
                DELETE FROM auth.refresh_tokens
                WHERE session_id IN (
                    SELECT id FROM auth.sessions WHERE user_id = ANY(%s::uuid[])
                )
                """,
                [str_ids],
            )
            cursor.execute(
                "DELETE FROM auth.sessions WHERE user_id = ANY(%s::uuid[])",
                [str_ids],
            )

<<<<<<< HEAD
    def fetch_emails_by_ids(self, user_ids: list[str], *, max_pages: int = 10) -> dict[str, str]:
        """Resolve user emails via Supabase GoTrue Admin API as a fallback when auth.users SQL is unavailable."""
        target_ids = {str(uid) for uid in user_ids if uid}
        if not target_ids or not self._base_url or not self._service_role_key:
            return {}

        resolved: dict[str, str] = {}
        per_page = 1000
        for page in range(1, max_pages + 1):
            url = f"{self._base_url}/auth/v1/admin/users?page={page}&per_page={per_page}"
            req = urllib_request.Request(
                url,
                method="GET",
                headers={
                    "apikey": self._service_role_key,
                    "Authorization": f"Bearer {self._service_role_key}",
                },
            )
            try:
                with urllib_request.urlopen(req, timeout=10) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
            except Exception as exc:
                logger.warning("Supabase Admin fetch_emails_by_ids failed on page %s: %s", page, type(exc).__name__)
                break

            users = payload.get("users") if isinstance(payload, dict) else None
            if not isinstance(users, list) or not users:
                break

            for user in users:
                if not isinstance(user, dict):
                    continue
                uid = user.get("id")
                email = user.get("email")
                if uid and str(uid) in target_ids and email:
                    resolved[str(uid)] = str(email)

            if len(resolved) >= len(target_ids) or len(users) < per_page:
                break

        return resolved
=======
    def sign_in_with_password(self, *, email: str, password: str) -> dict[str, object]:
        """Exchange email and password with Supabase GoTrue for a session payload."""
        if not self._base_url or not self._auth_api_key:
            raise UpstreamAuthException("Supabase Auth credentials are not configured.")

        url = f"{self._base_url}/auth/v1/token?grant_type=password"
        payload = json.dumps({"email": email, "password": password}).encode("utf-8")
        req = urllib_request.Request(
            url,
            data=payload,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "apikey": self._auth_api_key,
            },
        )
        try:
            with urllib_request.urlopen(req, timeout=10) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib_error.HTTPError as exc:
            if exc.code in {400, 401, 403}:
                raise UnauthorizedDomainException("Invalid email or password.") from exc
            logger.error("Supabase password sign-in failed with HTTP %s", exc.code)
            raise UpstreamAuthException("Failed to authenticate with Supabase Auth.") from exc
        except Exception as exc:
            logger.error("Supabase password sign-in error: %s", type(exc).__name__)
            raise UpstreamAuthException("Failed to communicate with Supabase Auth.") from exc

    def refresh_session(self, *, refresh_token: str) -> dict[str, object]:
        """Exchange a Supabase refresh token for a refreshed session payload."""
        if not self._base_url or not self._auth_api_key:
            raise UpstreamAuthException("Supabase Auth credentials are not configured.")

        url = f"{self._base_url}/auth/v1/token?grant_type=refresh_token"
        payload = json.dumps({"refresh_token": refresh_token}).encode("utf-8")
        req = urllib_request.Request(
            url,
            data=payload,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "apikey": self._auth_api_key,
            },
        )
        try:
            with urllib_request.urlopen(req, timeout=10) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib_error.HTTPError as exc:
            if exc.code in {400, 401, 403}:
                raise UnauthorizedDomainException("Invalid or expired refresh token.") from exc
            logger.error("Supabase token refresh failed with HTTP %s", exc.code)
            raise UpstreamAuthException("Failed to refresh session with Supabase Auth.") from exc
        except Exception as exc:
            logger.error("Supabase token refresh error: %s", type(exc).__name__)
            raise UpstreamAuthException("Failed to communicate with Supabase Auth.") from exc
>>>>>>> 6ff69b605a059e3840c9e84729de2166dbf4b3c0
