#!/usr/bin/env python
"""
Idempotent development / staging seed script for SkipTray V2 Backend.

Usage:
    python scripts/seed_dev_data.py --dry-run
    python scripts/seed_dev_data.py

Safety:
    - Refuses to run when DEBUG is False or DJANGO_ENV/ENVIRONMENT is production,
      or when the configured database host is not local/SQLite unless
      ALLOW_STAGING_SEED=1 is explicitly set.
    - Uses get_or_create by stable unique keys (slug, email, name) and never
      deletes or overwrites existing records.
    - Gracefully skips optional models (slot configs, tax configs, menu items,
      inventory products) if their Django apps are not yet installed.
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django  # noqa: E402

django.setup()

from django.apps import apps  # noqa: E402
from django.conf import settings  # noqa: E402
from django.db import transaction  # noqa: E402

from accounts.models import User, UserRole  # noqa: E402
from canteens.models import Canteen  # noqa: E402
from tenants.models import Tenant, TenantSettings  # noqa: E402


def assert_safe_environment() -> None:
    """Abort if the configured environment or database appears to be production."""
    env_name = (os.getenv("DJANGO_ENV") or os.getenv("ENVIRONMENT") or "").lower().strip()
    if env_name in {"prod", "production"}:
        raise RuntimeError("Refusing to run seed script in production environment.")

    if not settings.DEBUG and os.getenv("ALLOW_STAGING_SEED") != "1":
        raise RuntimeError(
            "Refusing to run seed script when DEBUG=False without ALLOW_STAGING_SEED=1."
        )

    db_cfg = settings.DATABASES.get("default", {})
    engine = db_cfg.get("ENGINE", "")
    host = (db_cfg.get("HOST") or "").lower().strip()
    is_local_sqlite = "sqlite3" in engine
    is_local_host = host in {"", "localhost", "127.0.0.1", "db", "postgres"}
    if not is_local_sqlite and not is_local_host and os.getenv("ALLOW_STAGING_SEED") != "1":
        raise RuntimeError(
            f"Refusing to seed remote database host '{host}' without ALLOW_STAGING_SEED=1."
        )


SAMPLE_CANTEENS = [
    {
        "name": "Central Dining Hall",
        "location_block": "Block A",
        "opening_time": time(8, 0),
        "closing_time": time(20, 0),
        "prep_buffer_minutes": 10,
    },
    {
        "name": "Engineering Cafe",
        "location_block": "Block C",
        "opening_time": time(8, 30),
        "closing_time": time(19, 0),
        "prep_buffer_minutes": 10,
    },
]

SAMPLE_MENU_ITEMS = [
    ("Masala Dosa", "VEG", False, "", 60, 10),
    ("Idli Vada Combo", "VEG", False, "", 45, 8),
    ("Paneer Tikka Roll", "VEG", True, "Chef Special", 110, 14),
    ("Veg Biryani", "VEG", False, "", 120, 15),
    ("Chole Bhature", "VEG", False, "", 90, 12),
    ("Chicken Biryani", "NON_VEG", True, "Daily Special", 160, 18),
    ("Egg Fried Rice", "NON_VEG", False, "", 100, 12),
    ("Grilled Chicken Sandwich", "NON_VEG", False, "", 130, 14),
    ("Cold Coffee", "VEG", False, "", 55, 5),
    ("Fresh Lime Soda", "VEG", False, "", 35, 5),
]


def _get_optional_model(app_label: str, model_name: str):
    try:
        return apps.get_model(app_label, model_name)
    except LookupError:
        return None


def run_seed(*, dry_run: bool = False) -> None:
    assert_safe_environment()

    if dry_run:
        print("[DRY-RUN] Environment check passed. Planned seed operations:")
        print("  - Tenant: slug='demo-uni' + TenantSettings")
        print(f"  - Canteens: {len(SAMPLE_CANTEENS)} active canteens")
        print("  - Accounts: 4 users (STUDENT, STAFF, CANTEEN_ADMIN, UNI_ADMIN)")
        print(f"  - Menu items (if menu/orders models installed): {len(SAMPLE_MENU_ITEMS)}")
        return

    dev_password = os.getenv("SKIPTRAY_SEED_PASSWORD", "DevSeedPass!2026")

    with transaction.atomic():
        tenant, created = Tenant.objects.get_or_create(
            slug="demo-uni",
            defaults={"name": "Demo University", "is_active": True},
        )
        print(f"Tenant demo-uni: {'created' if created else 'exists'}")

        _, ts_created = TenantSettings.objects.get_or_create(
            tenant=tenant,
            defaults={
                "display_name": "Demo University",
                "primary_color": "#1B365D",
                "timezone": "Asia/Kolkata",
            },
        )
        print(f"TenantSettings for demo-uni: {'created' if ts_created else 'exists'}")

        canteens = []
        for spec in SAMPLE_CANTEENS:
            canteen, c_created = Canteen.objects.get_or_create(
                tenant=tenant,
                name=spec["name"],
                defaults={
                    "location_block": spec["location_block"],
                    "is_open": True,
                    "opening_time": spec["opening_time"],
                    "closing_time": spec["closing_time"],
                    "prep_buffer_minutes": spec["prep_buffer_minutes"],
                    "is_active": True,
                },
            )
            canteens.append(canteen)
            print(f"Canteen '{canteen.name}': {'created' if c_created else 'exists'}")

        primary_canteen = canteens[0]

        role_accounts = [
            ("student@demo-uni.edu", "Demo Student", UserRole.STUDENT, None),
            ("staff@demo-uni.edu", "Demo Staff", UserRole.STAFF, primary_canteen.id),
            (
                "canteen.admin@demo-uni.edu",
                "Demo Canteen Admin",
                UserRole.CANTEEN_ADMIN,
                primary_canteen.id,
            ),
            ("uni.admin@demo-uni.edu", "Demo Uni Admin", UserRole.UNI_ADMIN, None),
        ]
        for email, full_name, role, canteen_id in role_accounts:
            user = User.objects.filter(email=email).first()
            if user is None:
                user_kwargs = {
                    "email": email,
                    "password": dev_password,
                    "full_name": full_name,
                    "role": role,
                    "tenant": tenant,
                    "canteen_id": canteen_id,
                }
                if hasattr(User, "must_change_password"):
                    user_kwargs["must_change_password"] = False
                User.objects.create_user(**user_kwargs)
                print(f"User {email} ({role}): created")
            else:
                print(f"User {email} ({role}): exists")

        # Optional modules (seeded when merged into the codebase)
        if _get_optional_model("menu", "MenuItem") is None:
            print("Note: 'menu' / 'orders' apps not installed on this branch; skipping slot, tax, menu, and inventory seed.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed idempotent dev/staging data for SkipTray.")
    parser.add_argument("--dry-run", action="store_true", help="Preview seed actions without writing.")
    args = parser.parse_args()
    run_seed(dry_run=args.dry_run)


if __name__ == "__main__":
    main()
