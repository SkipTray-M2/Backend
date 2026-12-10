"""Django management command to sweep expired unpaid payment stock holds (Unit 9)."""

from __future__ import annotations

from datetime import datetime, timezone
import logging

from django.core.management.base import BaseCommand

from interface.v1.container import build_use_cases

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Expire overdue unpaid payment intents and release their reserved inventory holds."

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--batch-size",
            type=int,
            default=100,
            help="Maximum number of expired payment intents to lock and sweep per run (1-500).",
        )

    def handle(self, *args, **options) -> None:
        batch_size = int(options.get("batch_size") or 100)
        now_utc = datetime.now(timezone.utc)
        use_case = build_use_cases()["release_expired_stock_holds"]

        try:
            result = use_case.execute(now_utc=now_utc, batch_size=batch_size)
        except Exception:
            logger.exception("Expired stock hold sweep failed.")
            raise

        expired_count = result["expired_count"]
        released_count = result["released_items_count"]
        logger.info(
            "sweep_expired_stock_holds completed: expired=%d released_units=%d",
            expired_count,
            released_count,
        )
        self.stdout.write(
            self.style.SUCCESS(
                f"Swept {expired_count} expired intent(s) and released {released_count} stock unit(s)."
            )
        )
