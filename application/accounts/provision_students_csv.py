"""Use cases for UNI_ADMIN bulk student CSV template download and provisioning import."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from application.common.uow import UnitOfWork
from application.ports import (
    AccountRepository,
    AuditLogRepository,
    SupabaseAuthGateway,
    TenantRepository,
)
from domain.accounts.policies import (
    MAX_STUDENT_CSV_BYTES,
    STUDENT_ROLE,
    build_student_provisioning_template_csv,
    generate_temporary_password,
    parse_student_provisioning_csv,
    validate_student_csv_row,
    verify_uni_admin_access,
)
from domain.common.exceptions import (
    EmailExistsException,
    NotFoundDomainException,
    TenantAccessDeniedException,
    TenantSuspendedException,
    UpstreamAuthException,
    ValidationDomainException,
)

logger = logging.getLogger(__name__)


def _decode_csv_bytes(raw_content: bytes | str) -> str:
    if isinstance(raw_content, str):
        if len(raw_content.encode("utf-8")) > MAX_STUDENT_CSV_BYTES:
            raise ValidationDomainException(
                "CSV file exceeds the 5 MB upload limit.",
                code="CSV_TOO_LARGE",
            )
        return raw_content
    if len(raw_content) > MAX_STUDENT_CSV_BYTES:
        raise ValidationDomainException(
            "CSV file exceeds the 5 MB upload limit.",
            code="CSV_TOO_LARGE",
        )
    try:
        return raw_content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValidationDomainException(
            "Uploaded file must be a valid UTF-8 encoded CSV.",
            code="INVALID_CSV_ENCODING",
        ) from exc


def _resolve_actor_tenant_id(
    *,
    actor_role: str | None,
    actor_tenant_id: UUID | None,
    tenant_repo: TenantRepository | None = None,
) -> UUID:
    verify_uni_admin_access(actor_role)
    if actor_tenant_id is None:
        raise TenantAccessDeniedException(
            "UNI_ADMIN account is not bound to a university tenant."
        )
    if tenant_repo is not None:
        tenant = tenant_repo.get_by_id(actor_tenant_id)
        if tenant is None:
            raise NotFoundDomainException(
                "University tenant was not found.",
                code="TENANT_NOT_FOUND",
            )
        if not tenant["is_active"]:
            raise TenantSuspendedException()
    return actor_tenant_id


class GetStudentProvisioningTemplateUseCase:
    """Return the canonical CSV template strictly for authenticated UNI_ADMIN actors."""

    def execute(
        self,
        *,
        actor_role: str | None,
        actor_tenant_id: UUID | None,
    ) -> dict[str, str]:
        _resolve_actor_tenant_id(
            actor_role=actor_role,
            actor_tenant_id=actor_tenant_id,
        )
        return {
            "filename": "student_provisioning_template.csv",
            "content": build_student_provisioning_template_csv(),
        }


@dataclass(frozen=True)
class BulkImportStudentsCommand:
    actor_id: UUID
    actor_role: str | None
    actor_tenant_id: UUID | None
    csv_content: bytes | str
    ip_address: str | None = None


class BulkImportStudentsUseCase:
    """Bulk-provision STUDENT accounts scoped strictly to actor_tenant_id."""

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        tenant_repo: TenantRepository,
        account_repo: AccountRepository,
        audit_repo: AuditLogRepository,
        auth_gateway: SupabaseAuthGateway,
    ) -> None:
        self._uow_factory = uow_factory
        self._tenant_repo = tenant_repo
        self._account_repo = account_repo
        self._audit_repo = audit_repo
        self._auth_gateway = auth_gateway

    def execute(self, cmd: BulkImportStudentsCommand) -> dict[str, Any]:
        tenant_id = _resolve_actor_tenant_id(
            actor_role=cmd.actor_role,
            actor_tenant_id=cmd.actor_tenant_id,
            tenant_repo=self._tenant_repo,
        )

        csv_text = _decode_csv_bytes(cmd.csv_content)
        parsed_rows = parse_student_provisioning_csv(csv_text)

        existing_roll_numbers = {
            val.strip().lower()
            for val in self._account_repo.list_student_id_numbers(tenant_id=tenant_id)
            if val and val.strip()
        }
        seen_emails: set[str] = set()

        created_count = 0
        skipped_count = 0
        failed_count = 0
        errors: list[dict[str, Any]] = []

        for parsed in parsed_rows:
            raw_email = (parsed.raw_data.get("email") or "").strip().lower()
            if parsed.format_error:
                failed_count += 1
                errors.append(
                    {
                        "row": parsed.row_number,
                        "email": raw_email or None,
                        "error": parsed.format_error,
                        "code": "INVALID_ROW_FORMAT",
                    }
                )
                continue

            try:
                student = validate_student_csv_row(parsed.raw_data)
            except ValidationDomainException as exc:
                failed_count += 1
                errors.append(
                    {
                        "row": parsed.row_number,
                        "email": raw_email or None,
                        "error": exc.message,
                        "code": exc.code,
                    }
                )
                continue

            roll_key = student.roll_number.lower() if student.roll_number else None
            if student.email in seen_emails or (roll_key and roll_key in existing_roll_numbers):
                skipped_count += 1
                continue

            temp_password = generate_temporary_password()
            try:
                auth_user_id = self._auth_gateway.create_user(
                    email=student.email,
                    password=temp_password,
                    name=student.name,
                )
            except EmailExistsException:
                seen_emails.add(student.email)
                skipped_count += 1
                continue
            except UpstreamAuthException as exc:
                failed_count += 1
                errors.append(
                    {
                        "row": parsed.row_number,
                        "email": student.email,
                        "error": exc.message,
                        "code": exc.code,
                    }
                )
                continue

            try:
                with self._uow_factory():
                    self._account_repo.create_student_profile(
                        user_id=auth_user_id,
                        name=student.name,
                        tenant_id=tenant_id,
                        id_number=student.roll_number,
                        department=student.department,
                        phone_number=student.phone_number,
                    )
                    self._audit_repo.record_provisioning_event(
                        tenant_id=tenant_id,
                        actor_id=cmd.actor_id,
                        target_user_id=auth_user_id,
                        action="STUDENT_PROVISIONED",
                        target_role=STUDENT_ROLE,
                        ip_address=cmd.ip_address,
                        metadata={
                            "email": student.email,
                            "roll_number": student.roll_number,
                            "department": student.department,
                        },
                    )
            except Exception as exc:  # noqa: BLE001 - keep batch resilient across repository/DB errors without Django imports
                logger.warning(
                    "Failed to persist student profile on CSV row %s: %s",
                    parsed.row_number,
                    type(exc).__name__,
                )
                try:
                    self._auth_gateway.delete_user(auth_user_id)
                except Exception as cleanup_exc:  # noqa: BLE001 - best-effort compensating rollback
                    logger.warning(
                        "Failed to clean up Supabase Auth user %s after row %s failure: %s",
                        auth_user_id,
                        parsed.row_number,
                        type(cleanup_exc).__name__,
                    )
                failed_count += 1
                errors.append(
                    {
                        "row": parsed.row_number,
                        "email": student.email,
                        "error": "Failed to persist student profile.",
                        "code": "PROVISIONING_PERSISTENCE_ERROR",
                    }
                )
                continue

            seen_emails.add(student.email)
            if roll_key:
                existing_roll_numbers.add(roll_key)
            created_count += 1

        return {
            "created_count": created_count,
            "skipped_count": skipped_count,
            "failed_count": failed_count,
            "errors": errors,
        }
