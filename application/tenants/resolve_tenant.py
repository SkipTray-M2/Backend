"""4-tier tenant resolution and actor-to-tenant access verification."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from application.ports import TenantRepository
from domain.common.exceptions import (
    NotFoundDomainException,
    TenantAccessDeniedException,
    TenantSuspendedException,
)

IGNORED_SUBDOMAINS = {"localhost", "127.0.0.1", "www", "api"}


class ResolveTenantUseCase:
    """Resolve tenant via Header -> Query -> Host subdomain -> 'default' fallback."""

    def __init__(self, tenant_repo: TenantRepository) -> None:
        self._tenant_repo = tenant_repo

    def execute(
        self,
        *,
        header_slug: str | None = None,
        query_slug: str | None = None,
        host: str | None = None,
    ) -> dict[str, Any]:
        slug = self._extract_slug(header_slug=header_slug, query_slug=query_slug, host=host)
        tenant = self._tenant_repo.get_by_slug(slug)
        if tenant is None:
            raise NotFoundDomainException(
                f"University tenant '{slug}' was not found.",
                code="TENANT_NOT_FOUND",
            )
        if not tenant["is_active"]:
            raise TenantSuspendedException()
        return tenant

    @staticmethod
    def _extract_slug(
        *,
        header_slug: str | None,
        query_slug: str | None,
        host: str | None,
    ) -> str:
        if header_slug and header_slug.strip():
            return header_slug.strip().lower()
        if query_slug and query_slug.strip():
            return query_slug.strip().lower()
        cleaned_host = (host or "").split(":")[0].strip().lower()
        if cleaned_host and cleaned_host not in {"localhost", "127.0.0.1"}:
            parts = cleaned_host.split(".")
            if len(parts) >= 2 and parts[0] and parts[0] not in IGNORED_SUBDOMAINS:
                return parts[0]
        return "default"


def verify_tenant_access(*, actor_tenant_id: UUID | None, resolved_tenant_id: UUID) -> None:
    """Ensure the authenticated actor belongs to the resolved university tenant."""
    if actor_tenant_id is None or str(actor_tenant_id) != str(resolved_tenant_id):
        raise TenantAccessDeniedException()
