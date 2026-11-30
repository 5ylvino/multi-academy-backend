"""School calendar events: holidays, exams, meetings, closures and the like.

An event is for the whole school, or for some levels only (a primary sports day). Dates are the
school's local dates; an all-day event has no times.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import StrEnum
from uuid import UUID

from app.domain.planning.timetable import minutes
from app.domain.shared.entity import Entity
from app.domain.shared.errors import Conflict, ValidationFailed
from app.domain.shared.ids import new_id

LEVELS = frozenset({"nursery", "primary", "secondary"})
MAX_SPAN = timedelta(days=120)


class EventCategory(StrEnum):
    HOLIDAY = "holiday"
    BREAK = "break"
    EXAM = "exam"
    EVENT = "event"
    MEETING = "meeting"
    CLOSURE = "closure"
    OTHER = "other"


@dataclass(kw_only=True, eq=False)
class CalendarEvent(Entity):
    tenant_id: UUID
    title: str
    description: str | None
    category: EventCategory
    starts_on: date
    ends_on: date
    start_time: int | None
    end_time: int | None
    levels: frozenset[str]
    created_by: UUID
    created_at: datetime
    updated_at: datetime
    cancelled: bool = False

    @classmethod
    def new(
        cls,
        *,
        tenant_id: UUID,
        title: str,
        description: str | None,
        category: EventCategory,
        starts_on: date,
        ends_on: date | None,
        start_time: str | None,
        end_time: str | None,
        levels: frozenset[str],
        by: UUID,
        now: datetime,
    ) -> CalendarEvent:
        event = cls(
            id=new_id(),
            tenant_id=tenant_id,
            title="",
            description=None,
            category=category,
            starts_on=starts_on,
            ends_on=starts_on,
            start_time=None,
            end_time=None,
            levels=frozenset(),
            created_by=by,
            created_at=now,
            updated_at=now,
        )
        event.change(
            title=title,
            description=description,
            category=category,
            starts_on=starts_on,
            ends_on=ends_on,
            start_time=start_time,
            end_time=end_time,
            levels=levels,
            now=now,
        )
        return event

    def change(
        self,
        *,
        title: str,
        description: str | None,
        category: EventCategory,
        starts_on: date,
        ends_on: date | None,
        start_time: str | None,
        end_time: str | None,
        levels: frozenset[str],
        now: datetime,
    ) -> None:
        if self.cancelled:
            raise Conflict("This event was cancelled.", code="event_cancelled")
        clean = " ".join(title.split())
        if not 2 <= len(clean) <= 120:
            raise ValidationFailed(
                "Give a title of 2 to 120 characters.", details={"field": "title"}
            )
        if description and len(description) > 2000:
            raise ValidationFailed(
                "Keep the description to 2000 characters.", details={"field": "description"}
            )
        last = ends_on or starts_on
        if last < starts_on:
            raise ValidationFailed(
                "The event must end on or after its first day.", details={"field": "ends_on"}
            )
        if last - starts_on > MAX_SPAN:
            raise ValidationFailed("Keep an event to 120 days.", details={"field": "ends_on"})
        if not levels <= LEVELS:
            raise ValidationFailed(
                "Pick nursery, primary or secondary.", details={"field": "levels"}
            )
        begin = minutes(start_time) if start_time else None
        end = minutes(end_time) if end_time else None
        if (begin is None) != (end is None):
            raise ValidationFailed(
                "Give both times, or neither for an all-day event.", details={"field": "end_time"}
            )
        if begin is not None and end is not None and last == starts_on and end <= begin:
            raise ValidationFailed(
                "The event must end after it starts.", details={"field": "end_time"}
            )
        self.title = clean
        self.description = description.strip() or None if description else None
        self.category = category
        self.starts_on, self.ends_on = starts_on, last
        self.start_time, self.end_time = begin, end
        self.levels = levels
        self.updated_at = now

    def cancel(self, now: datetime) -> None:
        self.cancelled = True
        self.updated_at = now

    def for_levels(self, levels: frozenset[str] | None) -> bool:
        """Whole-school events show for everyone; others for people in those levels."""
        return not self.levels or levels is None or bool(self.levels & levels)
