"""A demo or contact request sent from the public website, and how the sales team works it."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from app.domain.shared.errors import InvalidStateTransition, ValidationFailed
from app.domain.shared.value_objects import EmailAddress

NAME_MAX = 120
ORGANIZATION_MAX = 160
PHONE_MAX = 32
MESSAGE_MAX = 2000
NOTE_MAX = 2000
_PHONE = re.compile(r"^\+?[0-9 ()-]{7,32}$")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class EnquiryKind(StrEnum):
    DEMO = "demo"
    CONTACT = "contact"


class EnquiryStatus(StrEnum):
    NEW = "new"
    CONTACTED = "contacted"
    CLOSED = "closed"


#: A closed enquiry can be reopened; nothing goes back to "new" once someone has picked it up.
_ALLOWED: dict[EnquiryStatus, frozenset[EnquiryStatus]] = {
    EnquiryStatus.NEW: frozenset({EnquiryStatus.CONTACTED, EnquiryStatus.CLOSED}),
    EnquiryStatus.CONTACTED: frozenset({EnquiryStatus.CLOSED}),
    EnquiryStatus.CLOSED: frozenset({EnquiryStatus.CONTACTED}),
}


def reference_for(number: int) -> str:
    """The reference shown to the person, e.g. ``REQ-000042``. Same format as the old service."""
    return f"REQ-{number:06d}"


def _text(value: str, *, field: str, max_len: int, required: bool, multiline: bool = False) -> str:
    cleaned = _CONTROL.sub("", value).strip()
    if not multiline:
        cleaned = " ".join(cleaned.split())
    if required and not cleaned:
        raise ValidationFailed("This field is required.", details={"field": field})
    if len(cleaned) > max_len:
        raise ValidationFailed(f"Keep this under {max_len} characters.", details={"field": field})
    return cleaned


def _phone(value: str) -> str:
    cleaned = " ".join(value.split())
    if cleaned and not _PHONE.match(cleaned):
        raise ValidationFailed("Enter a valid phone number.", details={"field": "phone"})
    return cleaned


@dataclass(frozen=True, slots=True)
class Enquiry:
    id: UUID
    reference: str
    kind: EnquiryKind
    name: str
    email: str
    phone: str
    organization: str
    message: str
    status: EnquiryStatus
    note: str
    created_at: datetime
    updated_at: datetime
    updated_by: UUID | None = None

    @classmethod
    def submit(
        cls,
        *,
        id: UUID,
        number: int,
        kind: EnquiryKind,
        name: str,
        email: str,
        phone: str,
        organization: str,
        message: str,
        now: datetime,
    ) -> Enquiry:
        return cls(
            id=id,
            reference=reference_for(number),
            kind=kind,
            name=_text(name, field="name", max_len=NAME_MAX, required=True),
            email=EmailAddress(email).value,
            phone=_phone(phone),
            organization=_text(
                organization, field="organization", max_len=ORGANIZATION_MAX, required=True
            ),
            message=_text(
                message, field="message", max_len=MESSAGE_MAX, required=False, multiline=True
            ),
            status=EnquiryStatus.NEW,
            note="",
            created_at=now,
            updated_at=now,
        )

    def update(
        self,
        *,
        status: EnquiryStatus | None,
        note: str | None,
        actor_id: UUID,
        now: datetime,
    ) -> Enquiry:
        """Move the enquiry along and/or replace the team's internal note."""
        next_status = self.status
        if status is not None and status != self.status:
            if status not in _ALLOWED[self.status]:
                raise InvalidStateTransition(
                    f"An enquiry that is {self.status.value} can't be marked {status.value}.",
                    details={"field": "status"},
                )
            next_status = status
        next_note = (
            self.note
            if note is None
            else _text(note, field="note", max_len=NOTE_MAX, required=False, multiline=True)
        )
        return replace(
            self, status=next_status, note=next_note, updated_at=now, updated_by=actor_id
        )
