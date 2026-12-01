from __future__ import annotations

from datetime import date
from typing import Protocol
from uuid import UUID

from app.domain.planning.calendar import CalendarEvent
from app.domain.planning.lesson_notes import LessonNote, NoteStatus
from app.domain.planning.timetable import Period


class PlanningRepository(Protocol):
    # ---- timetable ----
    async def class_week(self, class_id: UUID, term_id: UUID) -> list[Period]: ...

    async def replace_class_week(
        self, class_id: UUID, term_id: UUID, periods: list[Period]
    ) -> None:
        """Raises Conflict (``teacher_clash``) if a teacher would be in two places at once."""
        ...

    async def teacher_week(self, teacher_id: UUID, term_id: UUID) -> list[tuple[UUID, Period]]:
        """Every period the teacher takes this term, with its class."""
        ...

    async def teacher_clashes(
        self, term_id: UUID, class_id: UUID, periods: list[Period]
    ) -> list[tuple[Period, UUID]]:
        """Periods that would put a teacher in another class at the same time, with that class."""
        ...

    # ---- calendar ----
    async def add_event(self, event: CalendarEvent) -> None: ...

    async def get_event(
        self, event_id: UUID, *, for_update: bool = False
    ) -> CalendarEvent | None: ...

    async def save_event(self, event: CalendarEvent) -> None: ...

    async def events_between(self, start: date, end: date) -> list[CalendarEvent]:
        """Events that touch the range, cancelled ones excluded."""
        ...

    # ---- lesson notes ----
    async def add_note(self, note: LessonNote) -> None: ...

    async def get_note(self, note_id: UUID, *, for_update: bool = False) -> LessonNote | None: ...

    async def find_note(
        self, class_id: UUID, subject_id: UUID, term_id: UUID, week: int
    ) -> LessonNote | None: ...

    async def save_note(self, note: LessonNote) -> None: ...

    async def notes(
        self,
        *,
        term_id: UUID,
        class_ids: set[UUID] | None,
        subject_id: UUID | None,
        author_id: UUID | None,
        status: NoteStatus | None,
        limit: int,
    ) -> list[LessonNote]: ...
