"""Consent to optional processing of a child's data.

The Nigeria Data Protection Act 2023 (section 31) requires a parent's or guardian's consent to
process a child's personal data, and a child is anyone under 18. Running the school (registers,
results, fees) rests on the school's own lawful basis; optional processing does not. The AI tutor
sends a learner's messages to a model provider, so it needs consent first.

A consent is a record, not a flag: who gave it, how (in the app, or on a paper form the school
keeps), when, and when and by whom it was withdrawn. Withdrawn consents stay as history; giving
consent again makes a new record. A student whose date of birth shows they are 18 or over
decides for themselves, so no guardian consent is needed; with no date of birth on file we
assume a child.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from uuid import UUID

from app.domain.shared.entity import Entity
from app.domain.shared.errors import Conflict, ValidationFailed
from app.domain.shared.ids import new_id

AGE_OF_MAJORITY = 18
MAX_NOTE = 280


class ConsentPurpose(StrEnum):
    AI_TUTOR = "ai_tutor"


class ConsentMethod(StrEnum):
    IN_APP = "in_app"  # a guardian agreed in the app
    PAPER = "paper"  # the school holds a signed form


def is_child(date_of_birth: date | None, today: date) -> bool:
    if date_of_birth is None:
        return True
    years = today.year - date_of_birth.year
    if (today.month, today.day) < (date_of_birth.month, date_of_birth.day):
        years -= 1
    return years < AGE_OF_MAJORITY


@dataclass(kw_only=True, eq=False)
class DataConsent(Entity):
    tenant_id: UUID
    student_id: UUID
    purpose: ConsentPurpose
    method: ConsentMethod
    given_by: UUID  # the guardian, or the staff member who recorded a paper form
    note: str | None
    given_at: datetime
    withdrawn_at: datetime | None = None
    withdrawn_by: UUID | None = None

    @classmethod
    def give(
        cls,
        *,
        tenant_id: UUID,
        student_id: UUID,
        purpose: ConsentPurpose,
        method: ConsentMethod,
        given_by: UUID,
        note: str | None,
        now: datetime,
    ) -> DataConsent:
        clean = " ".join(note.split()) if note else None
        if method is ConsentMethod.PAPER and not clean:
            raise ValidationFailed(
                "Say where the signed form is kept, or who signed it.", details={"field": "note"}
            )
        if clean and len(clean) > MAX_NOTE:
            raise ValidationFailed(
                f"Keep the note to {MAX_NOTE} characters.", details={"field": "note"}
            )
        return cls(
            id=new_id(),
            tenant_id=tenant_id,
            student_id=student_id,
            purpose=purpose,
            method=method,
            given_by=given_by,
            note=clean or None,
            given_at=now,
        )

    @property
    def active(self) -> bool:
        return self.withdrawn_at is None

    def withdraw(self, *, by: UUID, now: datetime) -> None:
        if not self.active:
            raise Conflict("This consent was already withdrawn.", code="consent_withdrawn")
        self.withdrawn_at = now
        self.withdrawn_by = by


__all__ = [
    "AGE_OF_MAJORITY",
    "ConsentMethod",
    "ConsentPurpose",
    "DataConsent",
    "is_child",
]
