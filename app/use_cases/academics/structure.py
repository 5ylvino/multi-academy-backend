"""Set up the academic calendar, classes and subjects, and enrol students."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from uuid import UUID

from app.domain.academics.grade_levels import check_code
from app.domain.academics.structure import (
    AcademicSession,
    Enrolment,
    EnrolmentStatus,
    SchoolClass,
    Subject,
    Term,
    normalise_code,
    number_terms,
)
from app.domain.identity.roles import Realm, SchoolRole
from app.domain.shared.errors import Conflict, NotFound, ValidationFailed
from app.use_cases.academics.grade_levels import require_level
from app.use_cases.academics.sections import ensure_works_in, scope_of
from app.use_cases.shared import audit
from app.use_cases.shared.ports import AuditEntry, Clock, Scope, UnitOfWork, UnitOfWorkFactory
from app.use_cases.shared.principal import Principal


def _class_fields(school_class: SchoolClass) -> dict[str, Any]:
    return {
        "name": school_class.name,
        "code": school_class.code,
        "grade_level": school_class.grade_level,
        "capacity": school_class.capacity,
        "class_teacher_id": str(school_class.class_teacher_id)
        if school_class.class_teacher_id
        else None,
        "active": school_class.active,
    }


def _level(value: str) -> str:
    return check_code(value, "grade_level")


async def _ensure_level_offered(uow: UnitOfWork, tenant_id: UUID, level: str) -> None:
    await require_level(uow, level)


async def _level_order(uow: UnitOfWork) -> dict[str, int]:
    return {g.code: g.ordinal for g in await uow.sections.grade_levels(include_inactive=True)}


# ---- views -------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TermView:
    id: UUID
    session_id: UUID
    number: int
    name: str
    starts_on: date
    ends_on: date
    is_current: bool

    @classmethod
    def of(cls, t: Term) -> TermView:
        return cls(t.id, t.session_id, t.number, t.name, t.starts_on, t.ends_on, t.is_current)


@dataclass(frozen=True, slots=True)
class SessionView:
    id: UUID
    name: str
    starts_on: date
    ends_on: date
    is_current: bool
    terms: list[TermView]

    @classmethod
    def of(cls, s: AcademicSession, terms: list[Term]) -> SessionView:
        ordered = sorted(terms, key=lambda t: t.starts_on)
        return cls(
            s.id, s.name, s.starts_on, s.ends_on, s.is_current, [TermView.of(t) for t in ordered]
        )


@dataclass(frozen=True, slots=True)
class ClassView:
    id: UUID
    name: str
    code: str
    grade_level: str
    class_teacher_id: UUID | None
    capacity: int | None
    active: bool
    subject_ids: list[UUID]

    @classmethod
    def of(cls, c: SchoolClass) -> ClassView:
        return cls(
            c.id,
            c.name,
            c.code,
            c.grade_level,
            c.class_teacher_id,
            c.capacity,
            c.active,
            sorted(c.subject_ids),
        )


@dataclass(frozen=True, slots=True)
class SubjectView:
    id: UUID
    name: str
    code: str
    grade_level: str
    description: str
    active: bool
    elective: bool = False

    @classmethod
    def of(cls, s: Subject) -> SubjectView:
        return cls(s.id, s.name, s.code, s.grade_level, s.description, s.active, s.elective)


@dataclass(frozen=True, slots=True)
class EnrolmentView:
    id: UUID
    student_id: UUID
    class_id: UUID
    session_id: UUID
    status: str
    enrolled_at: datetime

    @classmethod
    def of(cls, e: Enrolment) -> EnrolmentView:
        return cls(e.id, e.student_id, e.class_id, e.session_id, e.status.value, e.enrolled_at)


# ---- calendar ----------------------------------------------------------------------------


class AcademicCalendar:
    """Sessions and terms. Small, so one class keeps the related actions together."""

    def __init__(self, *, uow_factory: UnitOfWorkFactory, clock: Clock) -> None:
        self._uow_factory = uow_factory
        self._clock = clock

    async def create_session(
        self, actor: Principal, *, name: str, starts_on: date, ends_on: date
    ) -> SessionView:
        actor.require_realm(Realm.SCHOOL)
        actor.require("academic_sessions:manage")
        tenant_id = actor.school_tenant_id
        session = AcademicSession.create(
            tenant_id=tenant_id,
            name=name,
            starts_on=starts_on,
            ends_on=ends_on,
            now=self._clock.now(),
        )
        async with self._uow_factory(Scope.tenant(tenant_id)) as uow:
            for existing in await uow.academics.list_sessions():
                if existing.name.lower() == session.name.lower():
                    raise Conflict(
                        "A session with this name already exists.", details={"field": "name"}
                    )
                if existing.starts_on < session.ends_on and session.starts_on < existing.ends_on:
                    raise Conflict("Sessions can't overlap.", details={"overlaps": existing.name})
            await uow.academics.add_session(session)
            uow.audit(
                audit.by(
                    actor,
                    "academics.session_created",
                    target_type="academic_session",
                    target_id=session.id,
                    name=session.name,
                    starts_on=session.starts_on.isoformat(),
                    ends_on=session.ends_on.isoformat(),
                )
            )
            await uow.commit()
        return SessionView.of(session, [])

    async def add_term(
        self,
        actor: Principal,
        *,
        session_id: UUID,
        name: str | None,
        starts_on: date,
        ends_on: date,
    ) -> TermView:
        """Add a term to a session. Terms are numbered by date, so adding one before others
        renumbers them (and renames those still carrying a default name)."""
        actor.require_realm(Realm.SCHOOL)
        actor.require("academic_terms:manage")
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            session = await uow.academics.get_session(session_id)
            if session is None:
                raise NotFound("Session not found.")
            term = Term.create(session=session, name=name, starts_on=starts_on, ends_on=ends_on)
            others = await uow.academics.list_terms(session.id)
            for other in others:
                if other.starts_on < term.ends_on and term.starts_on < other.ends_on:
                    raise Conflict("Terms can't overlap.", details={"overlaps": other.name})
            if name is not None and any(o.name == term.name for o in others):
                raise Conflict(
                    "This session already has a term with that name.", details={"field": "name"}
                )
            number_terms([*others, term])
            await uow.academics.add_term(term)
            await uow.academics.renumber_terms(others)
            # A school with no current term yet starts on the one that is running today, so
            # registers, fees and results have a term without a separate step.
            today = self._clock.now().date()
            made_current = (
                term.starts_on <= today <= term.ends_on
                and await uow.academics.current_term() is None
            )
            if made_current:
                await uow.academics.make_current(term)
                term.is_current = True
            uow.audit(
                audit.by(
                    actor,
                    "academics.term_added",
                    target_type="term",
                    target_id=term.id,
                    session_id=str(session.id),
                    number=term.number,
                    name=term.name,
                    starts_on=term.starts_on.isoformat(),
                    ends_on=term.ends_on.isoformat(),
                    made_current=made_current,
                )
            )
            await uow.commit()
        return TermView.of(term)

    async def set_current_term(self, actor: Principal, term_id: UUID) -> TermView:
        actor.require_realm(Realm.SCHOOL)
        actor.require("academic_terms:manage")
        tenant_id = actor.school_tenant_id
        async with self._uow_factory(Scope.tenant(tenant_id)) as uow:
            term = await uow.academics.get_term(term_id)
            if term is None:
                raise NotFound("Term not found.")
            await uow.academics.make_current(term)
            term.is_current = True
            uow.audit(
                AuditEntry(
                    action="academics.current_term_set",
                    actor_id=actor.user_id,
                    actor_realm=Realm.SCHOOL,
                    tenant_id=tenant_id,
                    target_type="term",
                    target_id=str(term.id),
                    metadata={"session_id": str(term.session_id), "number": term.number},
                )
            )
            await uow.commit()
        return TermView.of(term)

    async def list_sessions(self, actor: Principal) -> list[SessionView]:
        actor.require_realm(Realm.SCHOOL)
        actor.require("dashboards:view")
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            sessions = await uow.academics.list_sessions()
            views = [SessionView.of(s, await uow.academics.list_terms(s.id)) for s in sessions]
        return sorted(views, key=lambda v: v.starts_on, reverse=True)


# ---- classes and subjects ----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CreateClassCommand:
    name: str
    code: str
    grade_level: str
    capacity: int | None
    class_teacher_id: UUID | None


class ClassesAndSubjects:
    def __init__(self, *, uow_factory: UnitOfWorkFactory) -> None:
        self._uow_factory = uow_factory

    async def _ensure_teacher(
        self, uow: UnitOfWork, teacher_id: UUID | None, level: str, field: str
    ) -> None:
        if teacher_id is None:
            return
        teacher = await uow.users.get(teacher_id)
        teaching = {
            SchoolRole.CLASS_TEACHER.value,
            SchoolRole.SUBJECT_TEACHER.value,
            SchoolRole.HEAD_TEACHER.value,
        }
        if teacher is None or not (teacher.roles & teaching):
            raise ValidationFailed("Pick a teacher from your school.", details={"field": field})
        await ensure_works_in(uow, teacher_id, level, field)

    async def create_class(self, actor: Principal, cmd: CreateClassCommand) -> ClassView:
        actor.require_realm(Realm.SCHOOL)
        actor.require("classes:create")
        tenant_id = actor.school_tenant_id
        level = _level(cmd.grade_level)
        school_class = SchoolClass.create(
            tenant_id=tenant_id,
            name=cmd.name,
            code=cmd.code,
            grade_level=level,
            capacity=cmd.capacity,
            class_teacher_id=cmd.class_teacher_id,
        )
        async with self._uow_factory(Scope.tenant(tenant_id)) as uow:
            await _ensure_level_offered(uow, tenant_id, level)
            (await scope_of(uow, actor)).require(level)
            if await uow.academics.class_code_exists(school_class.code):
                raise Conflict("A class with this code already exists.", details={"field": "code"})
            await self._ensure_teacher(uow, cmd.class_teacher_id, level, "class_teacher_id")
            await uow.academics.add_class(school_class)
            uow.audit(
                audit.by(
                    actor,
                    "academics.class_created",
                    target_type="class",
                    target_id=school_class.id,
                    **_class_fields(school_class),
                )
            )
            await uow.commit()
        return ClassView.of(school_class)

    async def update_class(
        self,
        actor: Principal,
        class_id: UUID,
        *,
        name: str | None,
        capacity: int | None,
        class_teacher_id: UUID | None,
        active: bool | None,
        clear_teacher: bool = False,
    ) -> ClassView:
        actor.require_realm(Realm.SCHOOL)
        actor.require("classes:update")
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            school_class = await uow.academics.get_class(class_id)
            if school_class is None:
                raise NotFound("Class not found.")
            (await scope_of(uow, actor)).require(school_class.grade_level)
            before = _class_fields(school_class)
            if name is not None:
                school_class.rename(name)
            if capacity is not None:
                school_class.set_capacity(capacity)
            if clear_teacher:
                school_class.class_teacher_id = None
            elif class_teacher_id is not None:
                await self._ensure_teacher(
                    uow, class_teacher_id, school_class.grade_level, "class_teacher_id"
                )
                school_class.class_teacher_id = class_teacher_id
            if active is not None:
                school_class.active = active
            await uow.academics.save_class(school_class)
            diff = audit.changes(before, _class_fields(school_class))
            if diff:
                uow.audit(
                    audit.by(
                        actor,
                        "academics.class_updated",
                        target_type="class",
                        target_id=school_class.id,
                        changes=diff,
                    )
                )
            await uow.commit()
        return ClassView.of(school_class)

    async def list_classes(
        self, actor: Principal, *, level: str | None, include_inactive: bool
    ) -> list[ClassView]:
        actor.require_realm(Realm.SCHOOL)
        actor.require("classes:read")
        if level is not None:
            _level(level)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            classes = await uow.academics.list_classes(
                level=level, include_inactive=include_inactive
            )
            scope = await scope_of(uow, actor)
            order = await _level_order(uow)
        return [
            ClassView.of(c)
            for c in sorted(classes, key=lambda c: (order.get(c.grade_level, 999), c.code))
            if scope.covers(c.grade_level)
        ]

    async def create_subject(
        self,
        actor: Principal,
        *,
        name: str,
        code: str,
        grade_level: str,
        description: str,
        elective: bool = False,
    ) -> SubjectView:
        actor.require_realm(Realm.SCHOOL)
        actor.require("subjects:create")
        tenant_id = actor.school_tenant_id
        level = _level(grade_level)
        subject = Subject.create(
            tenant_id=tenant_id,
            name=name,
            code=code,
            grade_level=level,
            description=description,
            elective=elective,
        )
        async with self._uow_factory(Scope.tenant(tenant_id)) as uow:
            await _ensure_level_offered(uow, tenant_id, level)
            (await scope_of(uow, actor)).require(level)
            if await uow.academics.subject_code_exists(subject.code, level):
                raise Conflict(
                    "A subject with this code already exists for this level.",
                    details={"field": "code"},
                )
            await uow.academics.add_subject(subject)
            uow.audit(
                audit.by(
                    actor,
                    "academics.subject_created",
                    target_type="subject",
                    target_id=subject.id,
                    name=subject.name,
                    code=subject.code,
                    grade_level=subject.grade_level,
                    elective=subject.elective,
                )
            )
            await uow.commit()
        return SubjectView.of(subject)

    async def update_subject(
        self,
        actor: Principal,
        subject_id: UUID,
        *,
        name: str | None,
        description: str | None,
        elective: bool | None,
    ) -> SubjectView:
        """Rename a subject, or make it core or elective.

        Making a core subject elective means only students who choose it take it from now on;
        marks already entered stay on their score sheets.
        """
        actor.require_realm(Realm.SCHOOL)
        actor.require("subjects:update")
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            subject = await uow.academics.get_subject(subject_id)
            if subject is None:
                raise NotFound("Subject not found.")
            (await scope_of(uow, actor)).require(subject.grade_level)
            before = {"name": subject.name, "elective": subject.elective}
            subject.update(name=name, description=description, elective=elective)
            await uow.academics.save_subject(subject)
            uow.audit(
                audit.by(
                    actor,
                    "academics.subject_changed",
                    target_type="subject",
                    target_id=subject.id,
                    code=subject.code,
                    before=before,
                    after={"name": subject.name, "elective": subject.elective},
                )
            )
            await uow.commit()
        return SubjectView.of(subject)

    async def list_subjects(self, actor: Principal, *, level: str | None) -> list[SubjectView]:
        actor.require_realm(Realm.SCHOOL)
        actor.require("subjects:read")
        if level is not None:
            _level(level)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            subjects = await uow.academics.list_subjects(level=level)
            scope = await scope_of(uow, actor)
            order = await _level_order(uow)
        return [
            SubjectView.of(s)
            for s in sorted(subjects, key=lambda s: (order.get(s.grade_level, 999), s.code))
            if scope.covers(s.grade_level)
        ]

    async def link_subject(
        self,
        actor: Principal,
        *,
        class_id: UUID,
        subject_id: UUID,
        teacher_id: UUID | None,
        linked: bool,
    ) -> ClassView:
        actor.require_realm(Realm.SCHOOL)
        actor.require("classes:update")
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            school_class = await uow.academics.get_class(class_id)
            subject = await uow.academics.get_subject(subject_id)
            if school_class is None or subject is None:
                raise NotFound("Class or subject not found.")
            if subject.grade_level != school_class.grade_level:
                raise ValidationFailed(
                    "The subject and class are for different levels.",
                    details={"field": "subject_id"},
                )
            (await scope_of(uow, actor)).require(school_class.grade_level)
            if linked:
                await self._ensure_teacher(uow, teacher_id, school_class.grade_level, "teacher_id")
                await uow.academics.link_subject(class_id, subject_id, teacher_id)
                school_class.subject_ids.add(subject_id)
            else:
                await uow.academics.unlink_subject(class_id, subject_id)
                school_class.subject_ids.discard(subject_id)
            uow.audit(
                audit.by(
                    actor,
                    "academics.subject_linked" if linked else "academics.subject_unlinked",
                    target_type="class",
                    target_id=class_id,
                    subject_id=str(subject_id),
                    subject_code=subject.code,
                    teacher_id=str(teacher_id) if linked and teacher_id else None,
                )
            )
            await uow.commit()
        return ClassView.of(school_class)


# ---- enrolment ---------------------------------------------------------------------------


class Enrolments:
    def __init__(self, *, uow_factory: UnitOfWorkFactory, clock: Clock) -> None:
        self._uow_factory = uow_factory
        self._clock = clock

    async def enrol(self, actor: Principal, *, student_id: UUID, class_id: UUID) -> EnrolmentView:
        """Enrol into the class for the current session.

        Moving class withdraws the old enrolment first.
        """
        actor.require_realm(Realm.SCHOOL)
        actor.require("students:update")
        tenant_id = actor.school_tenant_id
        async with self._uow_factory(Scope.tenant(tenant_id)) as uow:
            term = await uow.academics.current_term()
            if term is None:
                raise ValidationFailed(
                    "Set the current term before enrolling students.", code="no_current_term"
                )
            school_class = await uow.academics.get_class(class_id, for_update=True)
            if school_class is None or not school_class.active:
                raise NotFound("Class not found.")
            scope = await scope_of(uow, actor)
            scope.require(school_class.grade_level)
            student = await uow.users.get(student_id)
            if student is None or SchoolRole.STUDENT.value not in student.roles:
                raise ValidationFailed(
                    "Pick a student from your school.", details={"field": "student_id"}
                )
            existing = await uow.academics.active_enrolment(student_id, term.session_id)
            if existing is not None:
                if existing.class_id == class_id:
                    return EnrolmentView.of(existing)
                current = await uow.academics.get_class(existing.class_id)
                if current is not None:
                    # Moving a student out of another section is for whoever covers both.
                    scope.require(current.grade_level)
                existing.status = EnrolmentStatus.WITHDRAWN
                await uow.academics.save_enrolment(existing)
                uow.audit(
                    audit.by(
                        actor,
                        "academics.student_withdrawn",
                        target_type="student",
                        target_id=student_id,
                        class_id=str(existing.class_id),
                        session_id=str(existing.session_id),
                        reason="moved_class",
                    )
                )
            if not school_class.has_room(
                await uow.academics.count_active_in_class(class_id, term.session_id)
            ):
                raise Conflict("This class is full.", code="class_full")
            enrolment = Enrolment.create(
                tenant_id=tenant_id,
                student_id=student_id,
                class_id=class_id,
                session_id=term.session_id,
                now=self._clock.now(),
            )
            await uow.academics.add_enrolment(enrolment)
            uow.audit(
                audit.by(
                    actor,
                    "academics.student_enrolled",
                    target_type="student",
                    target_id=student_id,
                    class_id=str(class_id),
                    class_code=school_class.code,
                    session_id=str(term.session_id),
                )
            )
            await uow.commit()
        return EnrolmentView.of(enrolment)

    async def roster(self, actor: Principal, class_id: UUID) -> list[EnrolmentView]:
        actor.require_realm(Realm.SCHOOL)
        actor.require("students:read")
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            school_class = await uow.academics.get_class(class_id)
            if school_class is None:
                raise NotFound("Class not found.")
            (await scope_of(uow, actor)).require(school_class.grade_level)
            term = await uow.academics.current_term()
            if term is None:
                return []
            enrolments = await uow.academics.roster(class_id, term.session_id)
        return [EnrolmentView.of(e) for e in enrolments]


__all__ = [
    "AcademicCalendar",
    "ClassesAndSubjects",
    "CreateClassCommand",
    "Enrolments",
    "normalise_code",
]
