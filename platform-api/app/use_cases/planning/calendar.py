"""The school calendar.

Staff with ``calendar:manage`` add holidays, exam weeks, meetings and closures. An event for
the whole school needs someone who covers the whole school; one for some levels needs someone who
covers each of them. Everyone in the school reads the calendar: whole-school events plus those
for the levels they (or their children) are in. Term dates come with it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from uuid import UUID

from app.domain.identity.roles import Realm
from app.domain.planning.calendar import CalendarEvent, EventCategory
from app.domain.planning.timetable import hhmm
from app.domain.shared.errors import NotFound, PermissionDenied, ValidationFailed
from app.domain.shared.levels import level_code, level_codes
from app.use_cases.academics.sections import scope_of
from app.use_cases.planning.common import family_classes, is_family
from app.use_cases.shared import audit
from app.use_cases.shared.ports import Clock, Scope, UnitOfWork, UnitOfWorkFactory
from app.use_cases.shared.principal import Principal

MANAGE = "calendar:manage"
MAX_RANGE = timedelta(days=400)


@dataclass(frozen=True, slots=True)
class EventInput:
    title: str
    category: EventCategory
    starts_on: date
    ends_on: date | None = None
    start_time: str | None = None
    end_time: str | None = None
    levels: frozenset[str] = frozenset()
    description: str | None = None


@dataclass(frozen=True, slots=True)
class EventView:
    id: UUID
    title: str
    description: str | None
    category: str
    starts_on: date
    ends_on: date
    start_time: str | None
    end_time: str | None
    all_day: bool
    levels: list[str]
    created_by: UUID
    updated_at: datetime
    cancelled: bool

    @classmethod
    def of(cls, e: CalendarEvent) -> EventView:
        return cls(
            id=e.id,
            title=e.title,
            description=e.description,
            category=e.category.value,
            starts_on=e.starts_on,
            ends_on=e.ends_on,
            start_time=hhmm(e.start_time) if e.start_time is not None else None,
            end_time=hhmm(e.end_time) if e.end_time is not None else None,
            all_day=e.start_time is None,
            levels=sorted(e.levels),
            created_by=e.created_by,
            updated_at=e.updated_at,
            cancelled=e.cancelled,
        )


@dataclass(frozen=True, slots=True)
class TermDates:
    id: UUID
    name: str
    session_name: str
    starts_on: date
    ends_on: date


@dataclass(frozen=True, slots=True)
class CalendarView:
    starts_on: date
    ends_on: date
    events: list[EventView]
    terms: list[TermDates]


async def _may_manage(uow: UnitOfWork, actor: Principal, levels: frozenset[str]) -> None:
    actor.require(MANAGE)
    scope = await scope_of(uow, actor)
    if not levels:
        if not scope.whole_school:
            raise PermissionDenied(
                "Only someone who covers the whole school can add a whole-school event. "
                "Pick your section's levels instead.",
                code="whole_school_only",
            )
        return
    for level in sorted(levels):
        scope.require(level)


def _levels(values: frozenset[str]) -> frozenset[str]:
    return level_codes(values)


async def _ensure_known(uow: UnitOfWork, levels: frozenset[str]) -> None:
    known = {g.code for g in await uow.sections.grade_levels()}
    if not levels <= known:
        raise ValidationFailed(
            "Pick levels your school teaches.",
            details={"field": "levels", "unknown": sorted(levels - known)},
        )


class SchoolCalendar:
    def __init__(self, *, uow_factory: UnitOfWorkFactory, clock: Clock) -> None:
        self._uow_factory = uow_factory
        self._clock = clock

    async def create(self, actor: Principal, data: EventInput) -> EventView:
        actor.require_realm(Realm.SCHOOL)
        levels = _levels(data.levels)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            await _ensure_known(uow, levels)
            await _may_manage(uow, actor, levels)
            event = CalendarEvent.new(
                tenant_id=actor.school_tenant_id,
                title=data.title,
                description=data.description,
                category=data.category,
                starts_on=data.starts_on,
                ends_on=data.ends_on,
                start_time=data.start_time,
                end_time=data.end_time,
                levels=levels,
                by=actor.user_id,
                now=self._clock.now(),
            )
            await uow.planning.add_event(event)
            uow.audit(
                audit.by(
                    actor,
                    "planning.event_created",
                    target_type="calendar_event",
                    target_id=event.id,
                    title=event.title,
                    category=event.category.value,
                    starts_on=event.starts_on.isoformat(),
                    ends_on=event.ends_on.isoformat(),
                    levels=sorted(event.levels),
                )
            )
            await uow.commit()
        return EventView.of(event)

    async def update(self, actor: Principal, event_id: UUID, data: EventInput) -> EventView:
        actor.require_realm(Realm.SCHOOL)
        levels = _levels(data.levels)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            event = await uow.planning.get_event(event_id, for_update=True)
            if event is None:
                raise NotFound("Event not found.")
            # Both who the event was for and who it will be for must be within reach.
            await _ensure_known(uow, levels)
            await _may_manage(uow, actor, event.levels)
            await _may_manage(uow, actor, levels)
            before = EventView.of(event)
            event.change(
                title=data.title,
                description=data.description,
                category=data.category,
                starts_on=data.starts_on,
                ends_on=data.ends_on,
                start_time=data.start_time,
                end_time=data.end_time,
                levels=levels,
                now=self._clock.now(),
            )
            await uow.planning.save_event(event)
            after = EventView.of(event)
            uow.audit(
                audit.by(
                    actor,
                    "planning.event_updated",
                    target_type="calendar_event",
                    target_id=event.id,
                    changes={
                        k: {"from": _plain(getattr(before, k)), "to": _plain(getattr(after, k))}
                        for k in (
                            "title",
                            "category",
                            "starts_on",
                            "ends_on",
                            "start_time",
                            "end_time",
                            "levels",
                        )
                        if getattr(before, k) != getattr(after, k)
                    },
                )
            )
            await uow.commit()
        return after

    async def cancel(self, actor: Principal, event_id: UUID) -> EventView:
        actor.require_realm(Realm.SCHOOL)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            event = await uow.planning.get_event(event_id, for_update=True)
            if event is None:
                raise NotFound("Event not found.")
            await _may_manage(uow, actor, event.levels)
            if event.cancelled:
                return EventView.of(event)
            event.cancel(self._clock.now())
            await uow.planning.save_event(event)
            uow.audit(
                audit.by(
                    actor,
                    "planning.event_cancelled",
                    target_type="calendar_event",
                    target_id=event.id,
                    title=event.title,
                    starts_on=event.starts_on.isoformat(),
                )
            )
            await uow.commit()
        return EventView.of(event)

    async def between(
        self, actor: Principal, *, starts_on: date, ends_on: date, level: str | None = None
    ) -> CalendarView:
        """Events and term dates that touch the range, for the levels this person follows."""
        actor.require_realm(Realm.SCHOOL)
        if ends_on < starts_on:
            raise ValidationFailed("The range must end after it starts.", details={"field": "to"})
        if ends_on - starts_on > MAX_RANGE:
            raise ValidationFailed("Ask for at most 400 days.", details={"field": "to"})
        if level is not None:
            level = level_code(level, "level")
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            follows = await self._levels_followed(uow, actor)
            if level is not None:
                if follows is not None and level not in follows:
                    raise PermissionDenied(
                        "This belongs to another section of the school.", code="other_section"
                    )
                follows = frozenset({level})
            events = [
                EventView.of(e)
                for e in await uow.planning.events_between(starts_on, ends_on)
                if e.for_levels(follows)
            ]
            terms = []
            for session in await uow.academics.list_sessions():
                if session.ends_on < starts_on or session.starts_on > ends_on:
                    continue
                for t in await uow.academics.list_terms(session.id):
                    if t.ends_on >= starts_on and t.starts_on <= ends_on:
                        terms.append(
                            TermDates(
                                id=t.id,
                                name=t.name,
                                session_name=session.name,
                                starts_on=t.starts_on,
                                ends_on=t.ends_on,
                            )
                        )
        terms.sort(key=lambda t: t.starts_on)
        return CalendarView(starts_on=starts_on, ends_on=ends_on, events=events, terms=terms)

    @staticmethod
    async def _levels_followed(uow: UnitOfWork, actor: Principal) -> frozenset[str] | None:
        """None means every level."""
        if is_family(actor):
            term = await uow.academics.current_term()
            if term is None:
                return frozenset()
            levels = set()
            for class_id in set((await family_classes(uow, actor, term.session_id)).values()):
                cls = await uow.academics.get_class(class_id)
                if cls is not None:
                    levels.add(cls.grade_level)
            return frozenset(levels)
        return (await scope_of(uow, actor)).level_filter()


def _plain(value: object) -> object:
    return value.isoformat() if isinstance(value, date) else value


__all__ = ["CalendarView", "EventInput", "EventView", "SchoolCalendar", "TermDates"]
