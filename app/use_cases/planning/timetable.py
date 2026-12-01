"""Class timetables.

Leaders with ``timetable:manage`` set a class's week for a term, within their section. Staff in
the section read any class's week; teachers also read their own week across classes; students
and parents read their class's week.
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from app.domain.academics.structure import SchoolClass
from app.domain.identity.roles import Realm
from app.domain.planning.timetable import DAYS, Period, check_week, hhmm
from app.domain.shared.errors import Conflict, NotFound, ValidationFailed
from app.use_cases.academics.sections import scope_for, scope_of
from app.use_cases.planning.common import (
    TEACHING_ROLES,
    child_and_class,
    class_of,
    family_classes,
    is_family,
    term_or_current,
)
from app.use_cases.shared import audit
from app.use_cases.shared.ports import Scope, UnitOfWork, UnitOfWorkFactory
from app.use_cases.shared.principal import Principal

MANAGE = "timetable:manage"
READ = "timetable:read"


@dataclass(frozen=True, slots=True)
class PeriodInput:
    day: int
    start: str
    end: str
    subject_id: UUID | None = None
    teacher_id: UUID | None = None
    label: str | None = None
    room: str | None = None
    meeting_url: str | None = None


@dataclass(frozen=True, slots=True)
class PeriodView:
    id: UUID
    day: int
    day_name: str
    start: str
    end: str
    subject_id: UUID | None
    subject_name: str | None
    teacher_id: UUID | None
    teacher_name: str | None
    label: str | None
    room: str | None
    class_id: UUID | None = None
    class_name: str | None = None
    elective: bool = False
    meeting_url: str | None = None


@dataclass(frozen=True, slots=True)
class TimetableView:
    term_id: UUID
    class_id: UUID | None
    class_name: str | None
    teacher_id: UUID | None
    periods: list[PeriodView]


async def _views(uow: UnitOfWork, items: list[tuple[UUID | None, Period]]) -> list[PeriodView]:
    subjects = {
        s: await uow.academics.get_subject(s)
        for s in {p.subject_id for _, p in items if p.subject_id}
    }
    names = await uow.users.school_names({p.teacher_id for _, p in items if p.teacher_id})
    classes = {c: await uow.academics.get_class(c) for c in {c for c, _ in items if c}}
    out = []
    for class_id, p in sorted(items, key=lambda x: (x[1].day, x[1].start)):
        subject = subjects.get(p.subject_id) if p.subject_id else None
        cls = classes.get(class_id) if class_id else None
        out.append(
            PeriodView(
                id=p.id,
                day=p.day,
                day_name=DAYS[p.day],
                start=hhmm(p.start),
                end=hhmm(p.end),
                subject_id=p.subject_id,
                subject_name=subject.name if subject else None,
                teacher_id=p.teacher_id,
                teacher_name=names.get(p.teacher_id) if p.teacher_id else None,
                label=p.label,
                room=p.room,
                class_id=class_id,
                class_name=cls.name if cls else None,
                elective=p.parallel,
                meeting_url=p.meeting_url,
            )
        )
    return out


class Timetables:
    def __init__(self, *, uow_factory: UnitOfWorkFactory) -> None:
        self._uow_factory = uow_factory

    async def set_class_week(
        self,
        actor: Principal,
        *,
        class_id: UUID,
        term_id: UUID | None,
        periods: list[PeriodInput],
    ) -> TimetableView:
        """Replace the class's whole week for the term. An empty list clears it."""
        actor.require_realm(Realm.SCHOOL)
        actor.require(MANAGE)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            # Locking the class serialises two leaders editing the same timetable.
            cls = await uow.academics.get_class(class_id, for_update=True)
            if cls is None or not cls.active:
                raise NotFound("Class not found.")
            (await scope_of(uow, actor)).require(cls.grade_level)
            term = await term_or_current(uow, term_id)
            week = await self._build(uow, cls, periods)
            check_week(week)
            clashes = await uow.planning.teacher_clashes(term.id, cls.id, week)
            if clashes:
                period, other_id = clashes[0]
                other = await uow.academics.get_class(other_id)
                teacher = await uow.users.get(period.teacher_id) if period.teacher_id else None
                who = teacher.full_name if teacher else "A teacher"
                raise Conflict(
                    f"{who} already teaches {other.name if other else 'another class'} on "
                    f"{DAYS[period.day]} at {hhmm(period.start)}.",
                    code="teacher_clash",
                    details={
                        "teacher_id": str(period.teacher_id),
                        "class_id": str(other_id),
                        "day": period.day,
                        "start": hhmm(period.start),
                    },
                )
            await uow.planning.replace_class_week(cls.id, term.id, week)
            uow.audit(
                audit.by(
                    actor,
                    "planning.timetable_set",
                    target_type="class",
                    target_id=cls.id,
                    term_id=str(term.id),
                    class_code=cls.code,
                    periods=len(week),
                )
            )
            view = TimetableView(
                term_id=term.id,
                class_id=cls.id,
                class_name=cls.name,
                teacher_id=None,
                periods=await _views(uow, [(None, p) for p in week]),
            )
            await uow.commit()
        return view

    async def _build(
        self, uow: UnitOfWork, cls: SchoolClass, periods: list[PeriodInput]
    ) -> list[Period]:
        teachers = await uow.academics.class_subject_teachers(cls.id)
        electives = {
            s.id
            for s in [await uow.academics.get_subject(i) for i in cls.subject_ids]
            if s is not None and s.elective
        }
        checked: set[UUID] = set()
        week = []
        for i, item in enumerate(periods):
            if item.subject_id is not None and item.subject_id not in cls.subject_ids:
                raise ValidationFailed(
                    f"{cls.name} doesn't take this subject.",
                    details={"field": f"periods[{i}].subject_id"},
                )
            teacher_id = item.teacher_id
            if teacher_id is None and item.subject_id is not None:
                # Default to whoever teaches the subject in this class.
                teacher_id = teachers.get(item.subject_id)
            if item.teacher_id is not None and item.teacher_id not in checked:
                await self._check_teacher(uow, item.teacher_id, cls, f"periods[{i}].teacher_id")
                checked.add(item.teacher_id)
            week.append(
                Period.new(
                    day=item.day,
                    start=item.start,
                    end=item.end,
                    subject_id=item.subject_id,
                    teacher_id=teacher_id,
                    label=item.label,
                    room=item.room,
                    parallel=item.subject_id in electives,
                    meeting_url=item.meeting_url,
                )
            )
        return week

    @staticmethod
    async def _check_teacher(
        uow: UnitOfWork, teacher_id: UUID, cls: SchoolClass, field: str
    ) -> None:
        user = await uow.users.get(teacher_id)
        if user is None or not (user.roles & TEACHING_ROLES):
            raise ValidationFailed("Pick a teacher from your school.", details={"field": field})
        if not (await scope_for(uow, teacher_id, user.roles)).covers(cls.grade_level):
            raise ValidationFailed(
                f"{user.full_name} doesn't work in this class's section.",
                details={"field": field},
                code="teacher_other_section",
            )

    async def class_week(
        self, actor: Principal, *, class_id: UUID, term_id: UUID | None
    ) -> TimetableView:
        actor.require_realm(Realm.SCHOOL)
        actor.require(READ)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            cls = await class_of(uow, class_id)
            term = await term_or_current(uow, term_id)
            if is_family(actor):
                if cls.id not in set((await family_classes(uow, actor, term.session_id)).values()):
                    raise NotFound("Class not found.")
            else:
                (await scope_of(uow, actor)).require(cls.grade_level)
            week = await uow.planning.class_week(cls.id, term.id)
            return TimetableView(
                term_id=term.id,
                class_id=cls.id,
                class_name=cls.name,
                teacher_id=None,
                periods=await _views(uow, [(None, p) for p in week]),
            )

    async def my_week(
        self, actor: Principal, *, term_id: UUID | None, student_id: UUID | None
    ) -> TimetableView:
        """A teacher's own week across classes, or a student's (or child's) class week."""
        actor.require_realm(Realm.SCHOOL)
        actor.require(READ)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            term = await term_or_current(uow, term_id)
            if is_family(actor):
                who, class_id = await child_and_class(uow, actor, term.session_id, student_id)
                cls = await class_of(uow, class_id)
                week = await self._own_periods(
                    uow, await uow.planning.class_week(cls.id, term.id), who, term.session_id
                )
                return TimetableView(
                    term_id=term.id,
                    class_id=cls.id,
                    class_name=cls.name,
                    teacher_id=None,
                    periods=await _views(uow, [(None, p) for p in week]),
                )
            if student_id is not None:
                raise ValidationFailed(
                    "Open the student's class timetable instead.", details={"field": "student_id"}
                )
            taught = await uow.planning.teacher_week(actor.user_id, term.id)
            return TimetableView(
                term_id=term.id,
                class_id=None,
                class_name=None,
                teacher_id=actor.user_id,
                periods=await _views(uow, [(c, p) for c, p in taught]),
            )

    @staticmethod
    async def _own_periods(
        uow: UnitOfWork, week: list[Period], student_id: UUID, session_id: UUID
    ) -> list[Period]:
        """A student's own week: core periods, and only the electives they chose."""
        found = await uow.academics.choices(session_id, {student_id})
        chosen = found.get(student_id, (None, set()))[1]
        return [p for p in week if not p.parallel or p.subject_id in chosen]


__all__ = ["MANAGE", "READ", "PeriodInput", "PeriodView", "TimetableView", "Timetables"]
