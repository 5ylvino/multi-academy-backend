"""Weekly lesson notes: the teacher's plan for a subject in a class, reviewed by a leader.

A teacher drafts and submits; a leader approves or returns it with a comment. Students and
parents of the class can read approved notes. An approved note doesn't change; a returned one goes
back to the teacher to edit and submit again.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from app.domain.shared.entity import Entity
from app.domain.shared.errors import Conflict, ValidationFailed
from app.domain.shared.ids import new_id

MAX_WEEK = 20


class NoteStatus(StrEnum):
    DRAFT = "draft"
    SUBMITTED = "submitted"
    APPROVED = "approved"
    RETURNED = "returned"


def _text(value: str | None, limit: int, field: str, *, required: bool = False) -> str | None:
    text = (value or "").strip()
    if required and not text:
        raise ValidationFailed("This can't be empty.", details={"field": field})
    if len(text) > limit:
        raise ValidationFailed(f"Keep this to {limit} characters.", details={"field": field})
    return text or None


@dataclass(kw_only=True, eq=False)
class LessonNote(Entity):
    tenant_id: UUID
    class_id: UUID
    subject_id: UUID
    term_id: UUID
    week: int
    topic: str
    objectives: str | None
    content: str
    resources: str | None
    status: NoteStatus
    author_id: UUID
    created_at: datetime
    updated_at: datetime
    submitted_at: datetime | None = None
    reviewed_by: UUID | None = None
    reviewed_at: datetime | None = None
    review_comment: str | None = None
    version: int = 1

    @classmethod
    def draft(
        cls,
        *,
        tenant_id: UUID,
        class_id: UUID,
        subject_id: UUID,
        term_id: UUID,
        week: int,
        topic: str,
        objectives: str | None,
        content: str,
        resources: str | None,
        by: UUID,
        now: datetime,
    ) -> LessonNote:
        if not 1 <= week <= MAX_WEEK:
            raise ValidationFailed(f"Pick a week from 1 to {MAX_WEEK}.", details={"field": "week"})
        note = cls(
            id=new_id(),
            tenant_id=tenant_id,
            class_id=class_id,
            subject_id=subject_id,
            term_id=term_id,
            week=week,
            topic="",
            objectives=None,
            content="",
            resources=None,
            status=NoteStatus.DRAFT,
            author_id=by,
            created_at=now,
            updated_at=now,
        )
        note._fill(topic=topic, objectives=objectives, content=content, resources=resources)
        return note

    def _fill(
        self, *, topic: str, objectives: str | None, content: str, resources: str | None
    ) -> None:
        self.topic = _text(topic, 200, "topic", required=True) or ""
        self.objectives = _text(objectives, 4000, "objectives")
        self.content = _text(content, 20000, "content", required=True) or ""
        self.resources = _text(resources, 2000, "resources")

    def edit(
        self,
        *,
        topic: str,
        objectives: str | None,
        content: str,
        resources: str | None,
        now: datetime,
    ) -> None:
        if self.status not in (NoteStatus.DRAFT, NoteStatus.RETURNED):
            raise Conflict("Only a draft or returned note can be changed.", code="note_locked")
        self._fill(topic=topic, objectives=objectives, content=content, resources=resources)
        self.updated_at = now
        self.version += 1

    def submit(self, now: datetime) -> None:
        if self.status not in (NoteStatus.DRAFT, NoteStatus.RETURNED):
            raise Conflict("This note has already been submitted.", code="note_locked")
        self.status = NoteStatus.SUBMITTED
        self.submitted_at = self.updated_at = now
        self.version += 1

    def review(self, *, approve: bool, comment: str | None, by: UUID, now: datetime) -> None:
        if self.status is not NoteStatus.SUBMITTED:
            raise Conflict("Only a submitted note can be reviewed.", code="note_not_submitted")
        if by == self.author_id:
            raise Conflict("Someone else reviews your note.", code="own_note")
        note = _text(comment, 2000, "comment", required=not approve)
        self.status = NoteStatus.APPROVED if approve else NoteStatus.RETURNED
        self.reviewed_by, self.reviewed_at, self.review_comment = by, now, note
        self.updated_at = now
        self.version += 1
