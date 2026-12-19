"""Unit tests for resilient _fetch_auth_emails and SupabaseAdminClient email fallback."""

from __future__ import annotations

import io
import json
from unittest.mock import MagicMock, patch
from urllib import error as urllib_error

from django.db import ProgrammingError
from django.test import SimpleTestCase

from infrastructure.persistence.repositories import _fetch_auth_emails
from infrastructure.supabase.client import SupabaseAdminClient


class FetchAuthEmailsResilienceTests(SimpleTestCase):
    def test_returns_empty_for_empty_user_ids(self) -> None:
        self.assertEqual(_fetch_auth_emails([]), {})

    def test_postgres_direct_query_success(self) -> None:
        uid = "11111111-1111-1111-1111-111111111111"
        mock_cursor = MagicMock()
        mock_cursor.fetchall.return_value = [(uid, "admin@skip.com")]
        mock_cm = MagicMock()
        mock_cm.__enter__.return_value = mock_cursor
        mock_cm.__exit__.return_value = False

        mock_conn = MagicMock()
        mock_conn.vendor = "postgresql"
        mock_conn.cursor.return_value = mock_cm

        with patch("infrastructure.persistence.repositories.connection", mock_conn):
            result = _fetch_auth_emails([uid])

        self.assertEqual(result, {uid: "admin@skip.com"})
        mock_cursor.execute.assert_called_once()

    def test_falls_back_to_supabase_admin_on_db_error(self) -> None:
        uid = "22222222-2222-2222-2222-222222222222"
        mock_cursor = MagicMock()
        mock_cursor.execute.side_effect = ProgrammingError("permission denied for table users")
        mock_cm = MagicMock()
        mock_cm.__enter__.return_value = mock_cursor
        mock_cm.__exit__.return_value = False
        mock_conn = MagicMock()
        mock_conn.vendor = "postgresql"
        mock_conn.cursor.return_value = mock_cm

        with (
            patch("infrastructure.persistence.repositories.connection", mock_conn),
            patch.object(
                SupabaseAdminClient,
                "fetch_emails_by_ids",
                return_value={uid: "fallback@skip.com"},
            ) as mock_fallback,
        ):
            result = _fetch_auth_emails([uid])

        self.assertEqual(result, {uid: "fallback@skip.com"})
        mock_fallback.assert_called_once_with([uid])

    def test_returns_empty_when_both_sql_and_fallback_fail(self) -> None:
        uid = "33333333-3333-3333-3333-333333333333"
        mock_cursor = MagicMock()
        mock_cursor.execute.side_effect = ProgrammingError("permission denied for schema auth")
        mock_cm = MagicMock()
        mock_cm.__enter__.return_value = mock_cursor
        mock_cm.__exit__.return_value = False
        mock_conn = MagicMock()
        mock_conn.vendor = "postgresql"
        mock_conn.cursor.return_value = mock_cm

        with (
            patch("infrastructure.persistence.repositories.connection", mock_conn),
            patch.object(
                SupabaseAdminClient,
                "fetch_emails_by_ids",
                side_effect=RuntimeError("network error"),
            ),
        ):
            result = _fetch_auth_emails([uid])

        self.assertEqual(result, {})


class SupabaseAdminFetchEmailsTests(SimpleTestCase):
    def test_fetch_emails_by_ids_parses_users_and_filters_targets(self) -> None:
        uid1 = "11111111-1111-1111-1111-111111111111"
        uid2 = "22222222-2222-2222-2222-222222222222"
        body = json.dumps(
            {
                "users": [
                    {"id": uid1, "email": "one@skip.com"},
                    {"id": "99999999-9999-9999-9999-999999999999", "email": "other@skip.com"},
                    {"id": uid2, "email": "two@skip.com"},
                ]
            }
        ).encode("utf-8")
        mock_resp = MagicMock()
        mock_resp.read.return_value = body
        mock_resp.__enter__.return_value = mock_resp
        mock_resp.__exit__.return_value = False

        client = SupabaseAdminClient(
            supabase_url="https://example.supabase.co",
            service_role_key="service-role-key",
        )
        with patch("infrastructure.supabase.client.urllib_request.urlopen", return_value=mock_resp):
            result = client.fetch_emails_by_ids([uid1, uid2])

        self.assertEqual(result, {uid1: "one@skip.com", uid2: "two@skip.com"})

    def test_fetch_emails_by_ids_handles_http_error_gracefully(self) -> None:
        client = SupabaseAdminClient(
            supabase_url="https://example.supabase.co",
            service_role_key="service-role-key",
        )
        err = urllib_error.HTTPError(
            url="https://example.supabase.co/auth/v1/admin/users",
            code=500,
            msg="Internal Server Error",
            hdrs=None,
            fp=io.BytesIO(b"error"),
        )
        with patch("infrastructure.supabase.client.urllib_request.urlopen", side_effect=err):
            result = client.fetch_emails_by_ids(["11111111-1111-1111-1111-111111111111"])

        self.assertEqual(result, {})
