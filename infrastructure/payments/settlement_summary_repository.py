"""Django ORM & schema-safe read repository for Canteen Admin settlement summaries (Task 39)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from django.db import connection

from application.payments.settlement_summary import (
    CanteenSettlementReadRepository,
    SettlementTransactionRow,
)
from domain.payments.settlement_summary import ELIGIBLE_PAID_STATUSES
from infrastructure.persistence.payment_models import PaymentIntentModel

_PAID_STATUSES = tuple(sorted(ELIGIBLE_PAID_STATUSES))


def _to_utc_datetime(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


class DjangoCanteenSettlementReadRepository(CanteenSettlementReadRepository):
    """Read-only repository querying payment_intents strictly scoped to tenant and canteen."""

    def list_settlement_transactions(
        self,
        *,
        tenant_id: UUID,
        canteen_id: UUID,
        start_utc: datetime,
        end_exclusive_utc: datetime,
    ) -> list[SettlementTransactionRow]:
        paid_rows = (
            PaymentIntentModel.objects.filter(
                tenant_id=tenant_id,
                canteen_id=canteen_id,
                created_at__gte=start_utc,
                created_at__lt=end_exclusive_utc,
                status__in=_PAID_STATUSES,
            )
            .order_by("created_at")
            .values_list("status", "amount_paise", "created_at")
        )
        results: list[SettlementTransactionRow] = [
            SettlementTransactionRow(
                status=str(status_val),
                amount_paise=int(amount_val),
                occurred_at=created_at_val,
            )
            for status_val, amount_val, created_at_val in paid_rows
        ]

        # Filter REFUNDED intents strictly by canonical refunded_at completion timestamp
        # when the column exists; never substitute created_at as refund completion time.
        with connection.cursor() as cursor:
            cols = {
                col.name
                for col in connection.introspection.get_table_description(
                    cursor, "payment_intents"
                )
            }
            if "refunded_at" in cols:
                is_sqlite = connection.vendor == "sqlite"
                db_tid = tenant_id.hex if is_sqlite else str(tenant_id)
                db_cid = canteen_id.hex if is_sqlite else str(canteen_id)
                cursor.execute(
                    """
                    SELECT status, amount_paise, refunded_at
                    FROM payment_intents
                    WHERE tenant_id = %s
                      AND canteen_id = %s
                      AND status = %s
                      AND refunded_at IS NOT NULL
                      AND refunded_at >= %s
                      AND refunded_at < %s
                    ORDER BY refunded_at ASC
                    """,
                    [
                        db_tid,
                        db_cid,
                        "REFUNDED",
                        start_utc,
                        end_exclusive_utc,
                    ],
                )
                for status_val, amount_val, refunded_at_val in cursor.fetchall():
                    results.append(
                        SettlementTransactionRow(
                            status=str(status_val),
                            amount_paise=int(amount_val),
                            occurred_at=_to_utc_datetime(refunded_at_val),
                        )
                    )

        return results
