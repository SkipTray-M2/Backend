"""Django ORM read repository for tenant-scoped payment intents (BE1 asg - 4)."""

from __future__ import annotations

from uuid import UUID

from application.payments.list_intents import (
    DEFAULT_PAGE_SIZE,
    PaymentIntentReadRepository,
    PaymentIntentRecordDTO,
)
from domain.payments.entities import PaymentStatus
from infrastructure.persistence.models import PublicCanteen
from infrastructure.persistence.payment_models import PaymentIntentModel


class DjangoPaymentIntentReadRepository(PaymentIntentReadRepository):
    """Read-only repository querying unmanaged `payment_intents` and `canteens` tables."""

    def list_by_tenant(
        self,
        *,
        tenant_id: UUID,
        status: str | None = None,
        canteen_id: UUID | None = None,
        page: int = 1,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> tuple[list[PaymentIntentRecordDTO], int]:
        qs = PaymentIntentModel.objects.filter(tenant_id=tenant_id)
        if status is not None:
            qs = qs.filter(status=status)
        if canteen_id is not None:
            qs = qs.filter(canteen_id=canteen_id)

        qs = qs.order_by("-created_at")
        total_count = qs.count()

        offset = (page - 1) * page_size
        rows = list(qs[offset : offset + page_size])
        if not rows:
            return [], total_count

        canteen_ids = {row.canteen_id for row in rows}
        canteen_names = dict(
            PublicCanteen.objects.filter(
                tenant_id=tenant_id,
                id__in=canteen_ids,
            ).values_list("id", "name")
        )

        records = [
            PaymentIntentRecordDTO(
                id=row.id,
                canteen_id=row.canteen_id,
                canteen_name=canteen_names.get(row.canteen_id, ""),
                user_id=row.user_id,
                provider=row.provider,
                provider_order_id=row.provider_order_id,
                amount_paise=row.amount_paise,
                currency=row.currency,
                status=row.status,
                order_id=(
                    row.order_id
                    if row.status == PaymentStatus.CONFIRMED.value
                    else None
                ),
                expires_at=row.expires_at,
                created_at=row.created_at,
            )
            for row in rows
        ]
        return records, total_count
