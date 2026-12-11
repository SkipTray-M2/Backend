"""Django ORM read repository for tenant-scoped payment intents (BE1 asg - 4)."""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

from application.payments.list_intents import (
    DEFAULT_PAGE_SIZE,
    PaymentIntentReadRepository,
    PaymentIntentRecordDTO,
)
from domain.payments.entities import PaymentStatus
from domain.payments.gst import split_gst_paise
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

        records: list[PaymentIntentRecordDTO] = []
        for row in rows:
            gst_amount_paise = int(row.gst_amount_paise or 0)
            cgst_paise, sgst_paise, igst_paise = split_gst_paise(gst_amount_paise)
            gst_rate = (
                Decimal(str(row.gst_rate_percent))
                if row.gst_rate_percent is not None
                else Decimal("0.00")
            )
            records.append(
                PaymentIntentRecordDTO(
                    id=row.id,
                    canteen_id=row.canteen_id,
                    canteen_name=canteen_names.get(row.canteen_id, ""),
                    user_id=row.user_id,
                    provider=row.provider,
                    provider_order_id=row.provider_order_id,
                    transaction_reference_number=row.transaction_reference_number,
                    subtotal_paise=int(row.subtotal_paise or 0),
                    gst_rate_percent=gst_rate,
                    gst_amount_paise=gst_amount_paise,
                    is_tax_inclusive=bool(row.is_tax_inclusive),
                    cgst_paise=cgst_paise,
                    sgst_paise=sgst_paise,
                    igst_paise=igst_paise,
                    amount_paise=int(row.amount_paise),
                    currency=row.currency,
                    status=row.status,
                    order_id=(
                        row.order_id
                        if row.status == PaymentStatus.PAID.value
                        else None
                    ),
                    expires_at=row.expires_at,
                    created_at=row.created_at,
                )
            )
        return records, total_count
