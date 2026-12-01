from __future__ import annotations

from datetime import date
from uuid import UUID

from sqlalchemy import delete, insert, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.planning.calendar import CalendarEvent, EventCategory
from app.domain.planning.lesson_notes import LessonNote, NoteStatus
from app.domain.planning.timetable import Period
from app.domain.shared.errors import Conflict
from app.infrastructure.persistence.models.planning import (
    CalendarEventRow,
    LessonNoteRow,
    PeriodRow,
)
from app.infrastructure.persistence.repositories.scope_state import ScopeState

#: Hard ceiling on one calendar read; the use case also bounds the date range.
MAX_EVENTS = 2000


def _period(r: PeriodRow) -> Period:
    return Period(
        id=r.id,
        day=r.day,
        start=r.start_minute,
        end=r.end_minute,
        subject_id=r.subject_id,
        teacher_id=r.teacher_id,
        label=r.label,
        room=r.room,
        parallel=r.parallel,
        meeting_url=r.meeting_url,
    )


def _event(r: CalendarEventRow) -> CalendarEvent:
    return CalendarEvent(
        id=r.id,
        tenant_id=r.tenant_id,
        title=r.title,
        description=r.description,
        category=EventCategory(r.category),
        starts_on=r.starts_on,
        ends_on=r.ends_on,
        start_time=r.start_minute,
        end_time=r.end_minute,
        levels=frozenset(r.levels or ()),
        created_by=r.created_by,
        created_at=r.created_at,
        updated_at=r.updated_at,
        cancelled=r.cancelled,
    )


def _event_values(e: CalendarEvent) -> dict[str, object]:
    return {
        "title": e.title,
        "description": e.description,
        "category": e.category.value,
        "starts_on": e.starts_on,
        "ends_on": e.ends_on,
        "start_minute": e.start_time,
        "end_minute": e.end_time,
        "levels": sorted(e.levels),
        "updated_at": e.updated_at,
        "cancelled": e.cancelled,
    }


def _note(r: LessonNoteRow) -> LessonNote:
    return LessonNote(
        id=r.id,
        tenant_id=r.tenant_id,
        class_id=r.class_id,
        subject_id=r.subject_id,
        term_id=r.term_id,
        week=r.week,
        topic=r.topic,
        objectives=r.objectives,
        content=r.content,
        resources=r.resources,
        status=NoteStatus(r.status),
        author_id=r.author_id,
        created_at=r.created_at,
        updated_at=r.updated_at,
        submitted_at=r.submitted_at,
        reviewed_by=r.reviewed_by,
        reviewed_at=r.reviewed_at,
        review_comment=r.review_comment,
        version=r.version,
    )


def _note_values(n: LessonNote) -> dict[str, object]:
    return {
        "topic": n.topic,
        "objectives": n.objectives,
        "content": n.content,
        "resources": n.resources,
        "status": n.status.value,
        "updated_at": n.updated_at,
        "submitted_at": n.submitted_at,
        "reviewed_by": n.reviewed_by,
        "reviewed_at": n.reviewed_at,
        "review_comment": n.review_comment,
        "version": n.version,
    }


class SqlPlanningRepository:
    def __init__(self, session: AsyncSession, scope: ScopeState) -> None:
        self._s = session
        self._scope = scope

    @property
    def _tid(self) -> UUID:
        if self._scope.tenant_id is None:
            raise RuntimeError("Planning needs a tenant scope.")
        return self._scope.tenant_id

    # ---- timetable -----------------------------------------------------------------------------

    async def class_week(self, class_id: UUID, term_id: UUID) -> list[Period]:
        p = PeriodRow
        rows = await self._s.scalars(
            select(p)
            .where(p.tenant_id == self._tid, p.term_id == term_id, p.class_id == class_id)
            .order_by(p.day, p.start_minute)
        )
        return [_period(r) for r in rows]

    async def replace_class_week(
        self, class_id: UUID, term_id: UUID, periods: list[Period]
    ) -> None:
        p = PeriodRow
        await self._s.execute(
            delete(p).where(p.tenant_id == self._tid, p.term_id == term_id, p.class_id == class_id)
        )
        if not periods:
            return
        try:
            await self._s.execute(
                insert(p),
                [
                    {
                        "tenant_id": self._tid,
                        "id": x.id,
                        "term_id": term_id,
                        "class_id": class_id,
                        "day": x.day,
                        "start_minute": x.start,
                        "end_minute": x.end,
                        "subject_id": x.subject_id,
                        "teacher_id": x.teacher_id,
                        "label": x.label,
                        "room": x.room,
                        "parallel": x.parallel,
                        "meeting_url": x.meeting_url,
                    }
                    for x in periods
                ],
            )
        except IntegrityError as exc:
            # The exclusion constraints caught a clash another leader saved a moment ago.
            raise Conflict(
                "A teacher on this timetable was just booked elsewhere at the same time. "
                "Reload and try again.",
                code="teacher_clash",
            ) from exc

    async def teacher_week(self, teacher_id: UUID, term_id: UUID) -> list[tuple[UUID, Period]]:
        p = PeriodRow
        rows = await self._s.scalars(
            select(p)
            .where(p.tenant_id == self._tid, p.term_id == term_id, p.teacher_id == teacher_id)
            .order_by(p.day, p.start_minute)
        )
        return [(r.class_id, _period(r)) for r in rows]

    async def teacher_clashes(
        self, term_id: UUID, class_id: UUID, periods: list[Period]
    ) -> list[tuple[Period, UUID]]:
        teachers = {x.teacher_id for x in periods if x.teacher_id is not None}
        if not teachers:
            return []
        p = PeriodRow
        rows = list(
            await self._s.scalars(
                select(p).where(
                    p.tenant_id == self._tid,
                    p.term_id == term_id,
                    p.class_id != class_id,
                    p.teacher_id.in_(sorted(teachers)),
                )
            )
        )
        clashes: list[tuple[Period, UUID]] = []
        for mine in periods:
            for r in rows:
                if r.teacher_id == mine.teacher_id and mine.overlaps(_period(r)):
                    clashes.append((mine, r.class_id))
                    break
        return clashes

    # ---- calendar ------------------------------------------------------------------------------

    async def add_event(self, event: CalendarEvent) -> None:
        self._s.add(
            CalendarEventRow(
                tenant_id=self._tid,
                id=event.id,
                created_by=event.created_by,
                created_at=event.created_at,
                **_event_values(event),
            )
        )
        await self._s.flush()

    async def get_event(self, event_id: UUID, *, for_update: bool = False) -> CalendarEvent | None:
        stmt = select(CalendarEventRow).where(
            CalendarEventRow.tenant_id == self._tid, CalendarEventRow.id == event_id
        )
        if for_update:
            stmt = stmt.with_for_update()
        row = await self._s.scalar(stmt)
        return _event(row) if row else None

    async def save_event(self, event: CalendarEvent) -> None:
        await self._s.execute(
            update(CalendarEventRow)
            .where(CalendarEventRow.tenant_id == self._tid, CalendarEventRow.id == event.id)
            .values(**_event_values(event))
        )

    async def events_between(self, start: date, end: date) -> list[CalendarEvent]:
        e = CalendarEventRow
        rows = await self._s.scalars(
            select(e)
            .where(
                e.tenant_id == self._tid,
                e.cancelled.is_(False),
                e.starts_on <= end,
                e.ends_on >= start,
            )
            .order_by(e.starts_on, e.start_minute.nulls_first(), e.id)
            .limit(MAX_EVENTS)
        )
        return [_event(r) for r in rows]

    # ---- lesson notes --------------------------------------------------------------------------

    async def add_note(self, note: LessonNote) -> None:
        self._s.add(
            LessonNoteRow(
                tenant_id=self._tid,
                id=note.id,
                class_id=note.class_id,
                subject_id=note.subject_id,
                term_id=note.term_id,
                week=note.week,
                author_id=note.author_id,
                created_at=note.created_at,
                **_note_values(note),
            )
        )
        try:
            await self._s.flush()
        except IntegrityError as exc:
            raise Conflict(
                "There is already a note for this subject, class and week.",
                code="note_exists",
            ) from exc

    async def get_note(self, note_id: UUID, *, for_update: bool = False) -> LessonNote | None:
        stmt = select(LessonNoteRow).where(
            LessonNoteRow.tenant_id == self._tid, LessonNoteRow.id == note_id
        )
        if for_update:
            stmt = stmt.with_for_update()
        row = await self._s.scalar(stmt)
        return _note(row) if row else None

    async def find_note(
        self, class_id: UUID, subject_id: UUID, term_id: UUID, week: int
    ) -> LessonNote | None:
        n = LessonNoteRow
        row = await self._s.scalar(
            select(n).where(
                n.tenant_id == self._tid,
                n.class_id == class_id,
                n.subject_id == subject_id,
                n.term_id == term_id,
                n.week == week,
            )
        )
        return _note(row) if row else None

    async def save_note(self, note: LessonNote) -> None:
        await self._s.execute(
            update(LessonNoteRow)
            .where(LessonNoteRow.tenant_id == self._tid, LessonNoteRow.id == note.id)
            .values(**_note_values(note))
        )

    async def notes(
        self,
        *,
        term_id: UUID,
        class_ids: set[UUID] | None,
        subject_id: UUID | None,
        author_id: UUID | None,
        status: NoteStatus | None,
        limit: int,
    ) -> list[LessonNote]:
        n = LessonNoteRow
        stmt = select(n).where(n.tenant_id == self._tid, n.term_id == term_id)
        if class_ids is not None:
            if not class_ids:
                return []
            stmt = stmt.where(n.class_id.in_(sorted(class_ids)))
        if subject_id is not None:
            stmt = stmt.where(n.subject_id == subject_id)
        if author_id is not None:
            stmt = stmt.where(n.author_id == author_id)
        if status is not None:
            stmt = stmt.where(n.status == status.value)
        rows = await self._s.scalars(
            stmt.order_by(n.week.desc(), n.updated_at.desc(), n.id).limit(limit)
        )
        return [_note(r) for r in rows]
