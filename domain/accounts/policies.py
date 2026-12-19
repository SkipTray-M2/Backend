"""Account roles, provisioning invariants, strike policy, and favorite invariants."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import io
import re
import secrets
import string
from typing import Any
from uuid import UUID

from domain.common.exceptions import (
    ForbiddenDomainException,
    GuestExpiredException,
    UserSuspendedException,
    ValidationDomainException,
)

SUPER_ADMIN_ROLE = "SUPER_ADMIN"
UNI_ADMIN_ROLE = "UNI_ADMIN"
CANTEEN_ADMIN_ROLE = "CANTEEN_ADMIN"
STAFF_ROLE = "STAFF"
STUDENT_ROLE = "STUDENT"
TEACHER_ROLE = "TEACHER"
GUEST_ROLE = "GUEST"
CONSUMER_ROLES: frozenset[str] = frozenset({STUDENT_ROLE, TEACHER_ROLE, GUEST_ROLE})
PROVISIONABLE_UNI_USER_ROLES: frozenset[str] = frozenset({STUDENT_ROLE, TEACHER_ROLE, GUEST_ROLE})

FAVORITE_TYPES: frozenset[str] = frozenset({"ITEM", "PRESET"})
DEVICE_PLATFORMS: frozenset[str] = frozenset({"IOS", "ANDROID"})
STUDENT_PROVISIONING_CSV_HEADERS: tuple[str, ...] = (
    "name",
    "email",
    "roll_number",
    "department",
    "phone_number",
)
MAX_STUDENT_CSV_BYTES = 5 * 1024 * 1024
_EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_PHONE_CHARS_REGEX = re.compile(r"^\+?[0-9\-\s().]+$")
_INDIAN_MOBILE_REGEX = re.compile(r"^[6-9]\d{9}$")
_INDIAN_E164_REGEX = re.compile(r"^\+91[6-9]\d{9}$")
_E164_REGEX = re.compile(r"^\+[1-9]\d{6,14}$")


def validate_and_normalize_phone_number(raw_phone: Any) -> str | None:
    """Validate and normalize an E.164 or 10-digit Indian mobile number (or None to clear)."""
    if raw_phone is None:
        return None
    if not isinstance(raw_phone, str):
        raise ValidationDomainException(
            "Provide a valid E.164 or 10-digit Indian mobile number.",
            code="INVALID_PHONE_NUMBER",
        )

    stripped = raw_phone.strip()
    if not stripped:
        raise ValidationDomainException(
            "Provide a valid E.164 or 10-digit Indian mobile number.",
            code="INVALID_PHONE_NUMBER",
        )

    compact = re.sub(r"[\s\-()]+", "", stripped)
    if _INDIAN_MOBILE_REGEX.fullmatch(compact):
        return f"+91{compact}"

    if compact.startswith("+91"):
        if not _INDIAN_E164_REGEX.fullmatch(compact):
            raise ValidationDomainException(
                "Provide a valid E.164 or 10-digit Indian mobile number.",
                code="INVALID_PHONE_NUMBER",
            )
        return compact

    if not _E164_REGEX.fullmatch(compact):
        raise ValidationDomainException(
            "Provide a valid E.164 or 10-digit Indian mobile number.",
            code="INVALID_PHONE_NUMBER",
        )
    return compact


def verify_super_admin_access(
    actor_role: str | None,
    *,
    must_change_password: bool = False,
) -> None:
    """Tier 1 Super Admin guard: allows only SUPER_ADMIN with completed password setup."""
    if actor_role != SUPER_ADMIN_ROLE or must_change_password:
        raise ForbiddenDomainException("Platform access restricted to SUPER_ADMIN.")


def verify_uni_admin_access(actor_role: str | None) -> None:
    """Tier 2 University Admin guard."""
    if actor_role != UNI_ADMIN_ROLE:
        raise ForbiddenDomainException("Governance access restricted to UNI_ADMIN.")


def validate_password_strength(password: str) -> str:
    """Ensure password meets minimum length and non-whitespace policy."""
    if not password or len(password) < 8 or not password.strip():
        raise ValidationDomainException(
            "Password must be at least 8 non-whitespace characters long.",
            code="WEAK_PASSWORD",
        )
    return password


def _validate_account_credentials(*, email: str, name: str, password: str) -> tuple[str, str]:
    normalized_email = (email or "").strip().lower()
    if not _EMAIL_REGEX.fullmatch(normalized_email) or len(normalized_email) > 254:
        raise ValidationDomainException("Provide a valid institutional email address.", code="INVALID_EMAIL")

    cleaned_name = (name or "").strip()
    if not cleaned_name or len(cleaned_name) > 150:
        raise ValidationDomainException("Name must be between 1 and 150 characters.", code="INVALID_NAME")

    if not password or len(password) < 8:
        raise ValidationDomainException(
            "Temporary password must be at least 8 characters long.",
            code="WEAK_PASSWORD",
        )
    return normalized_email, cleaned_name


def generate_temporary_password(length: int = 16) -> str:
    """Generate a cryptographically strong temporary password meeting complexity rules."""
    target_len = max(12, length)
    upper = string.ascii_uppercase
    lower = string.ascii_lowercase
    digits = string.digits
    symbols = "!@#$%^&*-_"
    pool = upper + lower + digits + symbols
    chars = [
        secrets.choice(upper),
        secrets.choice(lower),
        secrets.choice(digits),
        secrets.choice(symbols),
        *[secrets.choice(pool) for _ in range(target_len - 4)],
    ]
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


def validate_uni_admin_inputs(*, email: str, name: str, password: str) -> tuple[str, str]:
    """Validate UNI_ADMIN provisioning inputs and return normalized (email, name)."""
    return _validate_account_credentials(email=email, name=name, password=password)


def validate_staff_inputs(
    *,
    email: str,
    name: str,
    password: str,
    id_number: str | None = None,
) -> tuple[str, str, str | None]:
    """Validate canteen STAFF provisioning inputs and return normalized (email, name, id_number)."""
    normalized_email, cleaned_name = _validate_account_credentials(
        email=email,
        name=name,
        password=password,
    )
    cleaned_id: str | None = None
    if id_number is not None:
        stripped = id_number.strip()
        if stripped:
            if len(stripped) > 64:
                raise ValidationDomainException(
                    "ID number must be at most 64 characters.",
                    code="INVALID_ID_NUMBER",
                )
            cleaned_id = stripped
    return normalized_email, cleaned_name, cleaned_id


@dataclass(frozen=True)
class ParsedStudentCsvRow:
    """Raw CSV row extracted for per-row validation during bulk student provisioning."""

    row_number: int
    raw_data: dict[str, str]
    format_error: str | None = None


@dataclass(frozen=True)
class ValidatedStudentRow:
    """Normalized and validated student attributes ready for account provisioning."""

    name: str
    email: str
    roll_number: str | None
    department: str | None
    phone_number: str | None


def build_student_provisioning_template_csv() -> str:
    """Render the bulk student provisioning CSV template with exact canonical headers."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(STUDENT_PROVISIONING_CSV_HEADERS)
    return buffer.getvalue()


def parse_student_provisioning_csv(csv_text: str) -> list[ParsedStudentCsvRow]:
    """Parse and validate CSV headers and non-empty data rows for student provisioning."""
    cleaned_text = (csv_text or "").lstrip("\ufeff")
    if not cleaned_text.strip():
        raise ValidationDomainException("Uploaded CSV file is empty.", code="EMPTY_CSV")

    reader = csv.reader(io.StringIO(cleaned_text, newline=""))
    try:
        header_row = next(reader, None)
    except csv.Error as exc:
        raise ValidationDomainException("Invalid CSV file format.", code="INVALID_CSV_FORMAT") from exc
    if header_row is None or all(not cell.strip() for cell in header_row):
        raise ValidationDomainException("Uploaded CSV file is empty.", code="EMPTY_CSV")

    normalized_headers = [cell.strip().lower() for cell in header_row]
    expected_set = set(STUDENT_PROVISIONING_CSV_HEADERS)
    if (
        len(normalized_headers) != len(STUDENT_PROVISIONING_CSV_HEADERS)
        or set(normalized_headers) != expected_set
    ):
        expected_str = ",".join(STUDENT_PROVISIONING_CSV_HEADERS)
        raise ValidationDomainException(
            f"Invalid CSV headers. Expected columns: {expected_str}.",
            code="INVALID_CSV_HEADERS",
        )

    parsed_rows: list[ParsedStudentCsvRow] = []
    try:
        for row_number, raw_row in enumerate(reader, start=2):
            if all(not cell.strip() for cell in raw_row):
                continue
            if len(raw_row) > len(normalized_headers):
                partial = {
                    header: (raw_row[idx] if idx < len(raw_row) else "")
                    for idx, header in enumerate(normalized_headers)
                }
                parsed_rows.append(
                    ParsedStudentCsvRow(
                        row_number=row_number,
                        raw_data=partial,
                        format_error="Row contains more columns than the CSV header.",
                    )
                )
                continue

            row_map = {
                header: (raw_row[idx] if idx < len(raw_row) else "")
                for idx, header in enumerate(normalized_headers)
            }
            parsed_rows.append(ParsedStudentCsvRow(row_number=row_number, raw_data=row_map))
    except csv.Error as exc:
        raise ValidationDomainException("Invalid CSV file format.", code="INVALID_CSV_FORMAT") from exc

    if not parsed_rows:
        raise ValidationDomainException(
            "Uploaded CSV file contains no student rows.",
            code="EMPTY_CSV",
        )

    return parsed_rows


def validate_student_csv_row(row_data: dict[str, str]) -> ValidatedStudentRow:
    """Validate and normalize one student CSV row according to profile invariants."""
    cleaned_name = (row_data.get("name") or "").strip()
    if not cleaned_name or len(cleaned_name) > 150:
        raise ValidationDomainException(
            "Name must be between 1 and 150 characters.",
            code="INVALID_NAME",
        )

    normalized_email = (row_data.get("email") or "").strip().lower()
    if not _EMAIL_REGEX.fullmatch(normalized_email) or len(normalized_email) > 254:
        raise ValidationDomainException(
            "Provide a valid email address.",
            code="INVALID_EMAIL",
        )

    raw_roll = (row_data.get("roll_number") or "").strip()
    cleaned_roll: str | None = None
    if raw_roll:
        if len(raw_roll) > 64:
            raise ValidationDomainException(
                "Roll number must be at most 64 characters.",
                code="INVALID_ROLL_NUMBER",
            )
        cleaned_roll = raw_roll

    raw_dept = (row_data.get("department") or "").strip()
    cleaned_dept: str | None = None
    if raw_dept:
        if len(raw_dept) > 120:
            raise ValidationDomainException(
                "Department must be at most 120 characters.",
                code="INVALID_DEPARTMENT",
            )
        cleaned_dept = raw_dept

    raw_phone = (row_data.get("phone_number") or "").strip()
    cleaned_phone: str | None = None
    if raw_phone:
        digits = "".join(ch for ch in raw_phone if ch.isdigit())
        if (
            len(raw_phone) > 32
            or not _PHONE_CHARS_REGEX.fullmatch(raw_phone)
            or not (7 <= len(digits) <= 15)
        ):
            raise ValidationDomainException(
                "Provide a valid phone number (7-15 digits).",
                code="INVALID_PHONE_NUMBER",
            )
        cleaned_phone = raw_phone

    return ValidatedStudentRow(
        name=cleaned_name,
        email=normalized_email,
        roll_number=cleaned_roll,
        department=cleaned_dept,
        phone_number=cleaned_phone,
    )


def parse_and_validate_guest_expiry(
    value: datetime | str | None,
    *,
    now_utc: datetime,
) -> datetime:
    """Parse an ISO-8601 timezone-aware timestamp and require it to be strictly in the future."""
    if value is None:
        raise ValidationDomainException(
            "guest_expires_at is required when provisioning a GUEST user.",
            code="GUEST_EXPIRY_REQUIRED",
        )

    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        raw = value.strip()
        if not raw:
            raise ValidationDomainException(
                "guest_expires_at is required when provisioning a GUEST user.",
                code="GUEST_EXPIRY_REQUIRED",
            )
        normalized_iso = f"{raw[:-1]}+00:00" if raw.endswith(("Z", "z")) else raw
        try:
            parsed = datetime.fromisoformat(normalized_iso)
        except ValueError as exc:
            raise ValidationDomainException(
                "guest_expires_at must be a valid ISO-8601 timestamp with timezone offset.",
                code="INVALID_GUEST_EXPIRY",
            ) from exc
    else:
        raise ValidationDomainException(
            "guest_expires_at must be a valid ISO-8601 timestamp with timezone offset.",
            code="INVALID_GUEST_EXPIRY",
        )

    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValidationDomainException(
            "guest_expires_at must include timezone information (e.g. 'Z' or '+00:00').",
            code="INVALID_GUEST_EXPIRY",
        )

    expires_utc = parsed.astimezone(timezone.utc)
    current_utc = now_utc.replace(tzinfo=timezone.utc) if now_utc.tzinfo is None else now_utc.astimezone(timezone.utc)
    if expires_utc <= current_utc:
        raise ValidationDomainException(
            "guest_expires_at must be a future timestamp.",
            code="INVALID_GUEST_EXPIRY",
        )
    return expires_utc


def ensure_guest_not_expired(
    *,
    role: str | None,
    guest_expires_at: datetime | None,
    now_utc: datetime,
) -> None:
    """Enforce authoritative UTC expiry checks for GUEST accounts across auth and sessions."""
    if role != GUEST_ROLE:
        return
    if guest_expires_at is None:
        raise GuestExpiredException("Guest account is missing an expiry timestamp.")

    expires_utc = (
        guest_expires_at.replace(tzinfo=timezone.utc)
        if guest_expires_at.tzinfo is None
        else guest_expires_at.astimezone(timezone.utc)
    )
    current_utc = (
        now_utc.replace(tzinfo=timezone.utc)
        if now_utc.tzinfo is None
        else now_utc.astimezone(timezone.utc)
    )
    if current_utc >= expires_utc:
        raise GuestExpiredException("Guest account access has expired.")


def validate_uni_user_provisioning_inputs(
    *,
    email: str,
    name: str,
    role: str,
    password: str,
    guest_expires_at: datetime | str | None,
    now_utc: datetime,
    roll_number: str | None = None,
    department: str | None = None,
    phone_number: str | None = None,
) -> tuple[str, str, str, datetime | None, str | None, str | None, str | None]:
    """Validate university user provisioning inputs for STUDENT, TEACHER, or GUEST roles."""
    normalized_role = (role or "").strip().upper()
    if normalized_role not in PROVISIONABLE_UNI_USER_ROLES:
        raise ValidationDomainException(
            f"Unsupported role '{role}'. Must be one of: GUEST, STUDENT, TEACHER.",
            code="INVALID_ROLE",
        )

    normalized_email, cleaned_name = _validate_account_credentials(
        email=email,
        name=name,
        password=password,
    )

    cleaned_roll: str | None = None
    if roll_number is not None:
        stripped_roll = str(roll_number).strip()
        if stripped_roll:
            if len(stripped_roll) > 64:
                raise ValidationDomainException(
                    "roll_number/id_number must be 64 characters or fewer.",
                    code="INVALID_ROLL_NUMBER",
                )
            cleaned_roll = stripped_roll

    cleaned_dept: str | None = None
    if department is not None:
        stripped_dept = str(department).strip()
        if stripped_dept:
            if len(stripped_dept) > 120:
                raise ValidationDomainException(
                    "department must be 120 characters or fewer.",
                    code="INVALID_DEPARTMENT",
                )
            cleaned_dept = stripped_dept

    cleaned_phone: str | None = None
    if phone_number is not None:
        stripped_phone = str(phone_number).strip()
        if stripped_phone:
            if len(stripped_phone) > 32 or not _PHONE_CHARS_REGEX.fullmatch(stripped_phone):
                raise ValidationDomainException(
                    "phone_number must be valid and 32 characters or fewer.",
                    code="INVALID_PHONE_NUMBER",
                )
            cleaned_phone = stripped_phone

    expires_utc: datetime | None = None
    if normalized_role == GUEST_ROLE:
        expires_utc = parse_and_validate_guest_expiry(guest_expires_at, now_utc=now_utc)

    return (
        normalized_email,
        cleaned_name,
        normalized_role,
        expires_utc,
        cleaned_roll,
        cleaned_dept,
        cleaned_phone,
    )


class StrikePolicy:
    """Consumer no-show strike evaluation and 3-strike 7-day suspension policy."""

    SUSPENSION_THRESHOLD = 3
    SUSPENSION_DAYS = 7

    @classmethod
    def ensure_not_suspended(
        cls,
        *,
        strike_count: int,
        suspended_until: datetime | None,
        now_utc: datetime,
    ) -> None:
        if (suspended_until is not None and suspended_until > now_utc) or (
            strike_count >= cls.SUSPENSION_THRESHOLD
        ):
            raise UserSuspendedException(
                strike_count=strike_count,
                suspended_until=suspended_until,
            )

    @classmethod
    def apply_no_show_strike(
        cls,
        *,
        strike_count: int,
        suspended_until: datetime | None,
        now_utc: datetime,
    ) -> tuple[int, datetime | None]:
        new_count = strike_count + 1
        new_suspended_until = suspended_until
        if new_count >= cls.SUSPENSION_THRESHOLD:
            new_suspended_until = now_utc + timedelta(days=cls.SUSPENSION_DAYS)
        return new_count, new_suspended_until


def validate_favorite_invariants(
    *,
    favorite_type: str,
    canteen_is_active: bool,
    canteen_tenant_id: UUID,
    actor_tenant_id: UUID,
    menu_item_id: UUID | None = None,
    preset_name: str | None = None,
    preset_items: list[dict[str, Any]] | None = None,
) -> str:
    """Validate consumer favorite invariants against tenant, canteen status, and type."""
    normalized_type = (favorite_type or "").strip().upper()
    if normalized_type not in FAVORITE_TYPES:
        raise ValidationDomainException(
            "favorite_type must be ITEM or PRESET.",
            code="INVALID_FAVORITE_TYPE",
        )

    if canteen_tenant_id != actor_tenant_id or not canteen_is_active:
        raise ValidationDomainException(
            "Favorites must reference an active canteen within your university tenant.",
            code="INVALID_CANTEEN",
        )

    if normalized_type == "ITEM" and menu_item_id is None:
        raise ValidationDomainException(
            "menu_item_id is required when favorite_type is ITEM.",
            code="MISSING_MENU_ITEM",
        )

    if normalized_type == "PRESET":
        cleaned_preset = (preset_name or "").strip()
        if not cleaned_preset or len(cleaned_preset) > 80:
            raise ValidationDomainException(
                "preset_name is required (1-80 chars) when favorite_type is PRESET.",
                code="INVALID_PRESET_NAME",
            )
        if not preset_items:
            raise ValidationDomainException(
                "preset_items must be non-empty when favorite_type is PRESET.",
                code="EMPTY_PRESET_ITEMS",
            )
        for item in preset_items:
            if not isinstance(item, dict) or not item.get("menu_item_id"):
                raise ValidationDomainException(
                    "Each preset item must include menu_item_id.",
                    code="INVALID_PRESET_ITEMS",
                )
            qty = item.get("quantity", 1)
            if not isinstance(qty, int) or qty < 1:
                raise ValidationDomainException(
                    "Each preset item quantity must be a positive integer.",
                    code="INVALID_PRESET_ITEMS",
                )

    return normalized_type
