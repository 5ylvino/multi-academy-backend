"""A person's school record beyond their account: admission number, gender, birthday, phone.

- Admission numbers are unique in a school, compared without case, and are how students without
  an email address sign in. A school may type its own or let the system issue the next one
  (``<year>/<number>``, for example ``2026/0042``).
- Phone numbers are kept in international form; Nigerian local numbers (``0803...``) become
  ``+234803...``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from uuid import UUID

from app.domain.shared.errors import ValidationFailed

ADMISSION_MAX = 20
_ADMISSION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9/\-]{0,19}$")
_PHONE_DIGITS = re.compile(r"^\+?[0-9]{7,15}$")
MIN_BIRTH_YEAR = 1900


class Gender(StrEnum):
    FEMALE = "female"
    MALE = "male"


def clean_admission_no(value: str | None) -> str | None:
    if value is None:
        return None
    text = value.strip().upper()
    if not text:
        return None
    if not _ADMISSION.match(text):
        raise ValidationFailed(
            "Admission numbers use letters, digits, / and -, up to 20 characters.",
            details={"field": "admission_no"},
        )
    return text


def issued_admission_no(year: int, number: int) -> str:
    return f"{year}/{number:04d}"


def normalise_phone(value: str | None, *, default_country: str = "234") -> str | None:
    if value is None:
        return None
    text = re.sub(r"[\s\-().]", "", value)
    if not text:
        return None
    if text.startswith("00"):
        text = "+" + text[2:]
    if not _PHONE_DIGITS.match(text):
        raise ValidationFailed("Enter a valid phone number.", details={"field": "phone"})
    if text.startswith("+"):
        return text
    if text.startswith("0"):
        return f"+{default_country}{text[1:]}"
    if text.startswith(default_country):
        return f"+{text}"
    raise ValidationFailed(
        "Start the number with 0 or the country code (for example +234).",
        details={"field": "phone"},
    )


def check_birthday(value: date | None, *, today: date) -> date | None:
    if value is None:
        return None
    if value > today or value.year < MIN_BIRTH_YEAR:
        raise ValidationFailed("Enter a real date of birth.", details={"field": "date_of_birth"})
    return value


@dataclass(kw_only=True)
class PersonProfile:
    tenant_id: UUID
    user_id: UUID
    admission_no: str | None = None
    gender: Gender | None = None
    date_of_birth: date | None = None
    phone: str | None = None
    address: str | None = None
    updated_at: datetime

    def update(
        self,
        *,
        admission_no: str | None,
        gender: Gender | None,
        date_of_birth: date | None,
        phone: str | None,
        address: str | None,
        now: datetime,
    ) -> None:
        self.admission_no = clean_admission_no(admission_no)
        self.gender = gender
        self.date_of_birth = check_birthday(date_of_birth, today=now.date())
        self.phone = normalise_phone(phone)
        text = " ".join((address or "").split())
        if len(text) > 300:
            raise ValidationFailed(
                "Keep the address to 300 characters.", details={"field": "address"}
            )
        self.address = text or None
        self.updated_at = now
