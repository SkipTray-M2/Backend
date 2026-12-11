"""Use case and read port for listing tenant payment intents (BE1 asg - 4)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Protocol
from uuid import UUID

from domain.payments.entities import PaymentStatus

DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100
VALID_PAYMENT_STATUSES = frozenset(status.value for status in PaymentStatus)


@dataclass(frozen=True)
class PaymentIntentRecordDTO:
    """Read DTO matching PaymentIntentRecord in docs/prds/6A - web.md."""

    id: UUID
    canteen_id: UUID
    canteen_name: str
    user_id: UUID
    provider: str
    provider_order_id: str
    amount_paise: int
    currency: str
    status: str
    order_id: UUID | None
    expires_at: datetime
    created_at: datetime
    transaction_reference_number: str | None = None
    subtotal_paise: int = 0
    gst_rate_percent: Decimal = Decimal("0.00")
    gst_amount_paise: int = 0
    is_tax_inclusive: bool = True
    cgst_paise: int = 0
    sgst_paise: int = 0
    igst_paise: int = 0

    def to_dict(self) -> dict[str, Any]:
        confirmed_order_id = (
            str(self.order_id)
            if self.status == PaymentStatus.PAID.value and self.order_id is not None
            else None
        )
        return {
            "id": str(self.id),
            "canteen_id": str(self.canteen_id),
            "canteen_name": self.canteen_name,
            "user_id": str(self.user_id),
            "provider": self.provider,
            "provider_order_id": self.provider_order_id,
            "transaction_reference_number": self.transaction_reference_number,
            "subtotal_paise": self.subtotal_paise,
            "gst_rate_percent": f"{Decimal(self.gst_rate_percent):.2f}",
            "gst_amount_paise": self.gst_amount_paise,
            "cgst_paise": self.cgst_paise,
            "sgst_paise": self.sgst_paise,
            "igst_paise": self.igst_paise,
            "is_tax_inclusive": self.is_tax_inclusive,
            "amount_paise": self.amount_paise,
            "currency": self.currency,
            "status": self.status,
            "order_id": confirmed_order_id,
            "expires_at": self.expires_at.isoformat(),
            "created_at": self.created_at.isoformat(),
        }


@dataclass(frozen=True)
class PaginatedPaymentIntentsDTO:
    """Paginated response container for tenant payment intents."""

    results: list[PaymentIntentRecordDTO]
    count: int
    page: int
    page_size: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "results": [item.to_dict() for item in self.results],
            "count": self.count,
            "page": self.page,
            "page_size": self.page_size,
        }


class PaymentIntentReadRepository(Protocol):
    """Read-only repository port for querying tenant-scoped payment intents."""

    def list_by_tenant(
        self,
        *,
        tenant_id: UUID,
        status: str | None = None,
        canteen_id: UUID | None = None,
        page: int = 1,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> tuple[list[PaymentIntentRecordDTO], int]:
        """Return (page_items, total_count) scoped strictly to tenant_id."""


class ListTenantPaymentIntentsUseCase:
    """List paginated payment intents for a tenant with optional status/canteen filters."""

    def __init__(self, repository: PaymentIntentReadRepository) -> None:
        self._repository = repository

    def execute(
        self,
        *,
        tenant_id: UUID,
        status: str | None = None,
        canteen_id: UUID | None = None,
        page: int = 1,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> PaginatedPaymentIntentsDTO:
        normalized_status: str | None = None
        if status is not None and status.strip():
            normalized_status = status.strip().upper()
            if normalized_status not in VALID_PAYMENT_STATUSES:
                raise ValueError(
                    f"Invalid payment intent status '{status}'. "
                    f"Expected one of: {', '.join(sorted(VALID_PAYMENT_STATUSES))}."
                )

        if page < 1:
            raise ValueError("page must be >= 1.")
        if page_size < 1 or page_size > MAX_PAGE_SIZE:
            raise ValueError(f"page_size must be between 1 and {MAX_PAGE_SIZE}.")

        items, total_count = self._repository.list_by_tenant(
            tenant_id=tenant_id,
            status=normalized_status,
            canteen_id=canteen_id,
            page=page,
            page_size=page_size,
        )
        return PaginatedPaymentIntentsDTO(
            results=items,
            count=total_count,
            page=page,
            page_size=page_size,
        )
