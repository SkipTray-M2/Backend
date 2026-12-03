"""Unit and API integration tests for PRD 1B Strikes, Favorites, and Push Devices."""

from __future__ import annotations

import unittest
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import jwt
from django.db import connection
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from domain.accounts.favorites import (
    validate_device_registration,
    validate_favorite_payload,
)
from domain.accounts.strikes import (
    UserSuspendedException,
    apply_no_show_strike,
    ensure_user_not_suspended,
)
from domain.common.exceptions import ValidationDomainException
from infrastructure.persistence.models import (
    PublicCanteen,
    PublicProfile,
    PublicQuickMenuItem,
    PublicTenant,
    PublicUserDevice,
)

TEST_JWT_SECRET = "test-only-hs256-secret-32-bytes-minimum!"


def _make_jwt(user_id) -> str:
    now = datetime.now(tz=UTC)
    payload = {
        "sub": str(user_id),
        "email": "student@skiptray.com",
        "aud": "authenticated",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=30)).timestamp()),
    }
    return jwt.encode(payload, TEST_JWT_SECRET, algorithm="HS256")


class StrikesAndAccountDomainTests(unittest.TestCase):
    def test_strike_policy_suspension_and_escalation(self) -> None:
        now = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)
        ensure_user_not_suspended(strike_count=2, suspended_until=None, now_utc=now)
        ensure_user_not_suspended(
            strike_count=3,
            suspended_until=now - timedelta(minutes=1),
            now_utc=now,
        )

        with self.assertRaises(UserSuspendedException) as ctx:
            ensure_user_not_suspended(
                strike_count=3,
                suspended_until=now + timedelta(days=2),
                now_utc=now,
            )
        self.assertEqual(ctx.exception.code, "USER_SUSPENDED")
        self.assertEqual(ctx.exception.http_status, 403)

        s1, u1 = apply_no_show_strike(
            current_strikes=0, current_suspended_until=None, now_utc=now
        )
        self.assertEqual((s1, u1), (1, None))

        s3, u3 = apply_no_show_strike(
            current_strikes=2, current_suspended_until=None, now_utc=now
        )
        self.assertEqual(s3, 3)
        self.assertEqual(u3, now + timedelta(days=7))

    def test_favorite_and_device_validation(self) -> None:
        item_id = uuid4()
        ftype, mid, pname, pitems = validate_favorite_payload(
            favorite_type="item",
            menu_item_id=item_id,
            preset_name=None,
            preset_items=None,
        )
        self.assertEqual((ftype, mid, pname, pitems), ("ITEM", item_id, None, None))

        with self.assertRaises(ValidationDomainException):
            validate_favorite_payload(
                favorite_type="PRESET",
                menu_item_id=None,
                preset_name="Lunch Combo",
                preset_items=[{"menu_item_id": str(item_id), "quantity": 0}],
            )

        tok, plat = validate_device_registration(
            push_token="ExponentPushToken[abc]", platform="ios"
        )
        self.assertEqual((tok, plat), ("ExponentPushToken[abc]", "IOS"))

        with self.assertRaises(ValidationDomainException):
            validate_device_registration(push_token="token", platform="WEB")


@override_settings(SUPABASE_JWT_SECRET=TEST_JWT_SECRET, SUPABASE_URL="")
class FavoritesAndDevicesAPITests(APITestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        is_pg = connection.vendor == "postgresql"
        uuid_t = "UUID" if is_pg else "TEXT"
        dt_t = "TIMESTAMPTZ" if is_pg else "TEXT"
        json_t = "JSONB" if is_pg else "TEXT"

        ddls = [
            f"CREATE TABLE IF NOT EXISTS tenants (id {uuid_t} PRIMARY KEY, name TEXT NOT NULL, slug TEXT NOT NULL UNIQUE, is_active BOOLEAN NOT NULL DEFAULT TRUE, created_at {dt_t} NOT NULL, updated_at {dt_t} NOT NULL)",
            f"CREATE TABLE IF NOT EXISTS profiles (id {uuid_t} PRIMARY KEY, name TEXT NOT NULL, id_number TEXT NULL, role TEXT NOT NULL DEFAULT 'STUDENT', strike_count INTEGER NOT NULL DEFAULT 0, suspended_until {dt_t} NULL, tenant_id {uuid_t} NULL, canteen_id {uuid_t} NULL, avatar_url TEXT NULL, must_change_password BOOLEAN NOT NULL DEFAULT FALSE)",
            f"CREATE TABLE IF NOT EXISTS canteens (id {uuid_t} PRIMARY KEY, tenant_id {uuid_t} NOT NULL, name TEXT NOT NULL, is_active BOOLEAN NOT NULL DEFAULT TRUE)",
            f"CREATE TABLE IF NOT EXISTS menu_items (id {uuid_t} PRIMARY KEY, tenant_id {uuid_t} NOT NULL, canteen_id {uuid_t} NOT NULL, name TEXT NOT NULL, is_special BOOLEAN NOT NULL DEFAULT FALSE, special_tag TEXT NULL, special_expires_at {dt_t} NULL, is_sold_out BOOLEAN NOT NULL DEFAULT FALSE, updated_at {dt_t} NOT NULL)",
            f"CREATE TABLE IF NOT EXISTS user_favorites (id {uuid_t} PRIMARY KEY, tenant_id {uuid_t} NOT NULL, user_id {uuid_t} NOT NULL, canteen_id {uuid_t} NOT NULL, favorite_type TEXT NOT NULL, menu_item_id {uuid_t} NULL, preset_name TEXT NULL, preset_items {json_t} NULL, created_at {dt_t} NOT NULL)",
            f"CREATE TABLE IF NOT EXISTS user_devices (id {uuid_t} PRIMARY KEY, tenant_id {uuid_t} NOT NULL, user_id {uuid_t} NOT NULL, push_token TEXT NOT NULL UNIQUE, platform TEXT NOT NULL, is_active BOOLEAN NOT NULL DEFAULT TRUE, updated_at {dt_t} NOT NULL)",
        ]
        with connection.cursor() as cursor:
            for ddl in ddls:
                cursor.execute(ddl)

    @classmethod
    def tearDownClass(cls):
        with connection.cursor() as cursor:
            for tbl in (
                "user_devices",
                "user_favorites",
                "menu_items",
                "canteens",
                "profiles",
                "tenants",
            ):
                cursor.execute(f"DROP TABLE IF EXISTS {tbl}")
        super().tearDownClass()

    def setUp(self) -> None:
        self.tenant = PublicTenant.objects.create(
            id=uuid4(), name="Uni One", slug="uni-one", is_active=True
        )
        self.canteen = PublicCanteen.objects.create(
            id=uuid4(), tenant_id=self.tenant.id, name="Central Mess", is_active=True
        )
        self.inactive_canteen = PublicCanteen.objects.create(
            id=uuid4(), tenant_id=self.tenant.id, name="Closed Cafe", is_active=False
        )
        self.student = PublicProfile.objects.create(
            id=uuid4(),
            name="Asha",
            role="STUDENT",
            tenant_id=self.tenant.id,
            must_change_password=False,
        )
        self.other_student = PublicProfile.objects.create(
            id=uuid4(),
            name="Ravi",
            role="TEACHER",
            tenant_id=self.tenant.id,
            must_change_password=False,
        )
        self.menu_item = PublicQuickMenuItem.objects.create(
            id=uuid4(),
            tenant_id=self.tenant.id,
            canteen_id=self.canteen.id,
            name="Paneer Wrap",
        )

    def _auth(self, user_id) -> dict[str, str]:
        return {"HTTP_AUTHORIZATION": f"Bearer {_make_jwt(user_id)}"}

    def test_favorites_crud_and_guards(self) -> None:
        # Inactive canteen rejected with 404
        inactive_res = self.client.post(
            "/api/v1/favorites/",
            {
                "favorite_type": "ITEM",
                "canteen_id": str(self.inactive_canteen.id),
                "menu_item_id": str(self.menu_item.id),
            },
            format="json",
            **self._auth(self.student.id),
        )
        self.assertEqual(inactive_res.status_code, status.HTTP_404_NOT_FOUND)

        # Create ITEM favorite
        create_res = self.client.post(
            "/api/v1/favorites/",
            {
                "favorite_type": "ITEM",
                "canteen_id": str(self.canteen.id),
                "menu_item_id": str(self.menu_item.id),
            },
            format="json",
            **self._auth(self.student.id),
        )
        self.assertEqual(create_res.status_code, status.HTTP_201_CREATED)
        fav_id = create_res.json()["id"]

        # Duplicate ITEM favorite returns 409
        dup_res = self.client.post(
            "/api/v1/favorites/",
            {
                "favorite_type": "ITEM",
                "canteen_id": str(self.canteen.id),
                "menu_item_id": str(self.menu_item.id),
            },
            format="json",
            **self._auth(self.student.id),
        )
        self.assertEqual(dup_res.status_code, status.HTTP_409_CONFLICT)

        # Create PRESET favorite
        preset_res = self.client.post(
            "/api/v1/favorites/",
            {
                "favorite_type": "PRESET",
                "canteen_id": str(self.canteen.id),
                "preset_name": "Quick Lunch",
                "preset_items": [
                    {"menu_item_id": str(self.menu_item.id), "quantity": 2}
                ],
            },
            format="json",
            **self._auth(self.student.id),
        )
        self.assertEqual(preset_res.status_code, status.HTTP_201_CREATED)

        list_res = self.client.get("/api/v1/favorites/", **self._auth(self.student.id))
        self.assertEqual(list_res.status_code, status.HTTP_200_OK)
        self.assertEqual(len(list_res.json()["results"]), 2)

        # Another user cannot delete
        forbidden_del = self.client.delete(
            f"/api/v1/favorites/{fav_id}/",
            **self._auth(self.other_student.id),
        )
        self.assertEqual(forbidden_del.status_code, status.HTTP_403_FORBIDDEN)

        # Owner can delete via query param or path
        ok_del = self.client.delete(
            f"/api/v1/favorites/?id={fav_id}",
            **self._auth(self.student.id),
        )
        self.assertEqual(ok_del.status_code, status.HTTP_204_NO_CONTENT)

    def test_register_device_upsert(self) -> None:
        res1 = self.client.post(
            "/api/v1/accounts/devices",
            {"push_token": "ExponentPushToken[dev1]", "platform": "ANDROID"},
            format="json",
            **self._auth(self.student.id),
        )
        self.assertEqual(res1.status_code, status.HTTP_200_OK)
        self.assertEqual(res1.json()["platform"], "ANDROID")

        # Re-registering same token updates user/platform in-place
        res2 = self.client.post(
            "/api/v1/accounts/devices",
            {"push_token": "ExponentPushToken[dev1]", "platform": "IOS"},
            format="json",
            **self._auth(self.other_student.id),
        )
        self.assertEqual(res2.status_code, status.HTTP_200_OK)
        self.assertEqual(res2.json()["platform"], "IOS")
        self.assertEqual(PublicUserDevice.objects.count(), 1)
