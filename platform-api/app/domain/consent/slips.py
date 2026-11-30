"""Consent slips.

A leader drafts a slip for one or more classes of one level (a trip, an event, a medical check,
photos), then sends it. Sending fixes who it is for: one answer per student in those classes,
waiting for a parent. A parent agrees or declines for their child, and may change their mind until
the reply-by time. The school closes it early or cancels it if plans change.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from enum import StrEnum
from uuid import UUID

from app.domain.shared.entity import Entity
from app.domain.shared.errors import Conflict, ValidationFailed
from app.domain.shared.ids import new_id

MAX_CLASSES = 30
REMIND_GAP = timedelta(hours=20)


class SlipKind(StrEnum):
    TRIP = "trip"
    EVENT = "event"
    MEDICAL = "medical"
    MEDIA = "media"
    OTHER = "other"


class SlipStatus(StrEnum):
    DRAFT = "draft"
    OPEN = "open"
    CLOSED = "closed"
    CANCELLED = "cancelled"


class Answer(StrEnum):
    PENDING = "pending"
    GIVEN = "given"
    DECLINED = "declined"


def _text(value: str | None, limit: int, field_name: str, *, required: bool = False) -> str | None:
    clean = (value or "").strip()
    if required and not clean:
        raise ValidationFailed("This can't be empty.", details={"field": field_name})
    if len(clean) > limit:
        raise ValidationFailed(f"Keep this to {limit} characters.", details={"field": field_name})
    return clean or None


@dataclass(kw_only=True, eq=False)
class Slip(Entity):
    tenant_id: UUID
    title: str
    details: str
    kind: SlipKind
    school_level: str
    class_ids: frozenset[UUID]
    event_on: date | None
    respond_by: datetime
    status: SlipStatus
    created_by: UUID
    created_at: datetime
    updated_at: datetime
    sent_at: datetime | None = None
    closed_at: datetime | None = None
    reminded_at: datetime | None = None
    version: int = 1

    @classmethod
    def draft(
        cls,
        *,
        tenant_id: UUID,
        school_level: str,
        by: UUID,
        now: datetime,
        title: str,
        details: str,
        kind: SlipKind,
        class_ids: frozenset[UUID],
        event_on: date | None,
        respond_by: datetime,
    ) -> Slip:
        slip = cls(
            id=new_id(),
            tenant_id=tenant_id,
            title="",
            details="",
            kind=kind,
            school_level=school_level,
            class_ids=frozenset(),
            event_on=None,
            respond_by=respond_by,
            status=SlipStatus.DRAFT,
            created_by=by,
            created_at=now,
            updated_at=now,
        )
        slip.revise(
            title=title,
            details=details,
            kind=kind,
            school_level=school_level,
            class_ids=class_ids,
            event_on=event_on,
            respond_by=respond_by,
            now=now,
        )
        return slip

    def revise(
        self,
        *,
        title: str,
        details: str,
        kind: SlipKind,
        school_level: str,
        class_ids: frozenset[UUID],
        event_on: date | None,
        respond_by: datetime,
        now: datetime,
    ) -> None:
        if self.status is not SlipStatus.DRAFT:
            raise Conflict("Only a draft can be changed.", code="slip_sent")
        if not class_ids or len(class_ids) > MAX_CLASSES:
            raise ValidationFailed(
                f"Pick 1 to {MAX_CLASSES} classes.", details={"field": "class_ids"}
            )
        if respond_by.tzinfo is None:
            raise ValidationFailed("Give a time zone.", details={"field": "respond_by"})
        if respond_by <= now:
            raise ValidationFailed(
                "The reply-by time must be in the future.", details={"field": "respond_by"}
            )
        if event_on is not None and event_on < respond_by.date() - timedelta(days=1):
            raise ValidationFailed(
                "Ask for replies before the day itself.", details={"field": "respond_by"}
            )
        title_clean = " ".join(title.split())
        if not 3 <= len(title_clean) <= 150:
            raise ValidationFailed(
                "Give a title of 3 to 150 characters.", details={"field": "title"}
            )
        self.title = title_clean
        self.details = _text(details, 5000, "details", required=True) or ""
        self.kind, self.school_level, self.class_ids = kind, school_level, class_ids
        self.event_on, self.respond_by = event_on, respond_by
        self.updated_at = now
        self.version += 1

    def send(self, now: datetime) -> None:
        if self.status is not SlipStatus.DRAFT:
            raise Conflict("This slip was already sent.", code="slip_sent")
        if self.respond_by <= now:
            raise ValidationFailed(
                "The reply-by time has passed. Change it first.", details={"field": "respond_by"}
            )
        self.status = SlipStatus.OPEN
        self.sent_at = self.updated_at = now
        self.version += 1

    def accepting(self, now: datetime) -> bool:
        return self.status is SlipStatus.OPEN and now < self.respond_by

    def close(self, now: datetime) -> None:
        if self.status is not SlipStatus.OPEN:
            raise Conflict("Only an open slip can be closed.", code="slip_not_open")
        self.status = SlipStatus.CLOSED
        self.closed_at = self.updated_at = now
        self.version += 1

    def cancel(self, now: datetime) -> None:
        if self.status in (SlipStatus.CANCELLED, SlipStatus.CLOSED):
            raise Conflict("This slip is already closed.", code="slip_not_open")
        self.status = SlipStatus.CANCELLED
        self.closed_at = self.updated_at = now
        self.version += 1

    def note_reminder(self, now: datetime) -> None:
        if not self.accepting(now):
            raise Conflict("Replies are closed.", code="slip_not_open")
        if self.reminded_at is not None and now - self.reminded_at < REMIND_GAP:
            raise Conflict("Parents were reminded less than a day ago.", code="reminded_recently")
        self.reminded_at = now


@dataclass(kw_only=True, eq=False)
class Reply:
    """One student's answer on a slip."""

    slip_id: UUID
    student_id: UUID
    class_id: UUID
    answer: Answer = Answer.PENDING
    answered_by: UUID | None = None
    answered_at: datetime | None = None
    note: str | None = None
    changes: int = field(default=0)

    def give(self, *, agree: bool, by: UUID, note: str | None, now: datetime) -> None:
        self.answer = Answer.GIVEN if agree else Answer.DECLINED
        self.answered_by, self.answered_at = by, now
        self.note = _text(note, 500, "note")
        self.changes += 1
