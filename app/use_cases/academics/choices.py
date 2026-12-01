"""Subject combinations, and which electives each student takes.

Other features ask ``takers`` who is on a subject's score sheet, exam or timetable period, so the
rule "core for everyone, electives for those who chose them" lives in one place.
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from app.domain.academics.combinations import (
    MAX_COMBINATIONS,
    Combination,
    check_extra,
    electives_of,
    resolve,
)
from app.domain.academics.combinations import takers as _takers
from app.domain.academics.structure import SchoolClass, Subject
from app.domain.identity.roles import Realm
from app.domain.shared.errors import Conflict, NotFound, ValidationFailed
from app.use_cases.academics.sections import scope_of
from app.use_cases.shared import audit
from app.use_cases.shared.ports import Clock, Scope, UnitOfWork, UnitOfWorkFactory
from app.use_cases.shared.principal import Principal

MAX_STUDENTS_PER_CALL = 200


async def takers(
    uow: UnitOfWork, subject: Subject | None, roster: set[UUID], session_id: UUID
) -> set[UUID]:
    """Students on the roster who take the subject this session."""
    if subject is None or not subject.elective:
        return set(roster)
    return _takers(subject, roster, await uow.academics.choosers(session_id, subject.id))


async def takes(
    uow: UnitOfWork, subject: Subject | None, student_id: UUID, session_id: UUID
) -> bool:
    return bool(await takers(uow, subject, {student_id}, session_id))


async def carry_choices(
    uow: UnitOfWork, *, student_id: UUID, old_session: UUID, new_session: UUID, cls: SchoolClass
) -> None:
    """Re-apply a promoted student's combination to the new class's electives."""
    found = (await uow.academics.choices(old_session, {student_id})).get(student_id)
    if found is None or found[0] is None:
        return
    combination = await uow.academics.get_combination(found[0])
    if combination is None or not combination.active:
        return
    electives = electives_of(
        [s for s in [await uow.academics.get_subject(i) for i in cls.subject_ids] if s]
    )
    await uow.academics.replace_choices(
        new_session,
        student_id,
        combination_id=combination.id,
        subject_ids=resolve(combination, electives),
    )


@dataclass(frozen=True, slots=True)
class CombinationView:
    id: UUID
    name: str
    description: str
    subject_codes: list[str]
    active: bool

    @classmethod
    def of(cls, c: Combination) -> CombinationView:
        return cls(c.id, c.name, c.description, sorted(c.subject_codes), c.active)


@dataclass(frozen=True, slots=True)
class ElectiveView:
    id: UUID
    code: str
    name: str


@dataclass(frozen=True, slots=True)
class StudentChoiceView:
    student_id: UUID
    student_name: str
    combination_id: UUID | None
    combination_name: str | None
    subject_ids: list[UUID]


@dataclass(frozen=True, slots=True)
class ClassChoicesView:
    class_id: UUID
    class_name: str
    session_id: UUID
    electives: list[ElectiveView]
    students: list[StudentChoiceView]


class SubjectChoices:
    def __init__(self, *, uow_factory: UnitOfWorkFactory, clock: Clock) -> None:
        self._uow_factory = uow_factory
        self._clock = clock

    # ---- combinations ---------------------------------------------------------------------

    async def combinations(
        self, actor: Principal, *, include_retired: bool = False
    ) -> list[CombinationView]:
        actor.require_realm(Realm.SCHOOL)
        actor.require("subjects:read")
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            found = await uow.academics.list_combinations(include_inactive=include_retired)
        return [CombinationView.of(c) for c in found]

    async def add_combination(
        self, actor: Principal, *, name: str, description: str, subject_codes: list[str]
    ) -> CombinationView:
        actor.require_realm(Realm.SCHOOL)
        actor.require("subjects:create")
        tenant_id = actor.school_tenant_id
        combination = Combination.create(
            tenant_id=tenant_id,
            name=name,
            description=description,
            codes=subject_codes,
            now=self._clock.now(),
        )
        async with self._uow_factory(Scope.tenant(tenant_id)) as uow:
            if await uow.academics.count_combinations() >= MAX_COMBINATIONS:
                raise ValidationFailed(
                    f"A school has at most {MAX_COMBINATIONS} combinations.",
                    code="too_many_combinations",
                )
            await self._check(uow, combination, other_than=None)
            await uow.academics.add_combination(combination)
            uow.audit(
                audit.by(
                    actor,
                    "academics.combination_added",
                    target_type="combination",
                    target_id=combination.id,
                    name=combination.name,
                    subject_codes=sorted(combination.subject_codes),
                )
            )
            await uow.commit()
        return CombinationView.of(combination)

    async def update_combination(
        self,
        actor: Principal,
        combination_id: UUID,
        *,
        name: str | None,
        description: str | None,
        subject_codes: list[str] | None,
        active: bool | None,
    ) -> CombinationView:
        """Change a combination. Students already on it keep this session's choices; the new
        subjects apply when choices are next set or the student is promoted."""
        actor.require_realm(Realm.SCHOOL)
        actor.require("subjects:update")
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            combination = await uow.academics.get_combination(combination_id)
            if combination is None:
                raise NotFound("Combination not found.")
            before = CombinationView.of(combination)
            combination.update(name=name, description=description, codes=subject_codes)
            if active is not None:
                combination.active = active
            await self._check(uow, combination, other_than=combination.id)
            await uow.academics.save_combination(combination)
            after = CombinationView.of(combination)
            uow.audit(
                audit.by(
                    actor,
                    "academics.combination_changed",
                    target_type="combination",
                    target_id=combination.id,
                    before={
                        "name": before.name,
                        "codes": before.subject_codes,
                        "active": before.active,
                    },
                    after={
                        "name": after.name,
                        "codes": after.subject_codes,
                        "active": after.active,
                    },
                )
            )
            await uow.commit()
        return after

    @staticmethod
    async def _check(uow: UnitOfWork, combination: Combination, *, other_than: UUID | None) -> None:
        if await uow.academics.combination_name_taken(combination.name, other_than=other_than):
            raise Conflict(
                "A combination with this name already exists.",
                details={"field": "name"},
                code="combination_name_taken",
            )
        unknown = combination.subject_codes - await uow.academics.elective_codes()
        if unknown:
            raise ValidationFailed(
                "Combinations list elective subjects. Make these subjects elective first, "
                "or check the codes.",
                details={"field": "subject_codes", "codes": sorted(unknown)},
                code="not_an_elective",
            )

    # ---- students' choices ----------------------------------------------------------------

    async def class_choices(self, actor: Principal, class_id: UUID) -> ClassChoicesView:
        actor.require_realm(Realm.SCHOOL)
        actor.require("students:read")
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            cls, session_id = await self._class(uow, actor, class_id)
            return await self._view(uow, cls, session_id)

    async def set_choices(
        self,
        actor: Principal,
        class_id: UUID,
        *,
        student_ids: list[UUID],
        combination_id: UUID | None,
        subject_ids: list[UUID],
    ) -> ClassChoicesView:
        """Set the electives of one or more students in the class for the current session.

        The combination's subjects and any extra electives are combined; the result replaces
        what the students took before. No combination and no subjects clears their electives.
        """
        actor.require_realm(Realm.SCHOOL)
        actor.require("students:update")
        if not student_ids:
            raise ValidationFailed("Pick at least one student.", details={"field": "student_ids"})
        if len(set(student_ids)) > MAX_STUDENTS_PER_CALL:
            raise ValidationFailed(
                f"Set at most {MAX_STUDENTS_PER_CALL} students at a time.",
                details={"field": "student_ids"},
            )
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            cls, session_id = await self._class(uow, actor, class_id)
            roster = {e.student_id for e in await uow.academics.roster(cls.id, session_id)}
            stray = set(student_ids) - roster
            if stray:
                raise ValidationFailed(
                    "Those students aren't in this class.",
                    details={"field": "student_ids", "student_ids": sorted(map(str, stray))},
                    code="not_in_class",
                )
            electives = await self._electives(uow, cls)
            combination = None
            if combination_id is not None:
                combination = await uow.academics.get_combination(combination_id)
                if combination is None or not combination.active:
                    raise ValidationFailed(
                        "Pick one of the school's combinations.",
                        details={"field": "combination_id"},
                    )
            chosen = resolve(combination, electives) | check_extra(subject_ids, electives)
            for student_id in sorted(set(student_ids)):
                await uow.academics.replace_choices(
                    session_id,
                    student_id,
                    combination_id=combination.id if combination else None,
                    subject_ids=chosen,
                )
            uow.audit(
                audit.by(
                    actor,
                    "academics.subject_choices_set",
                    target_type="class",
                    target_id=cls.id,
                    students=len(set(student_ids)),
                    combination=combination.name if combination else None,
                    subject_codes=sorted(electives[s].code for s in chosen),
                )
            )
            view = await self._view(uow, cls, session_id)
            await uow.commit()
        return view

    @staticmethod
    async def _class(uow: UnitOfWork, actor: Principal, class_id: UUID) -> tuple[SchoolClass, UUID]:
        cls = await uow.academics.get_class(class_id)
        if cls is None or not cls.active:
            raise NotFound("Class not found.")
        (await scope_of(uow, actor)).require(cls.grade_level)
        term = await uow.academics.current_term()
        if term is None:
            raise ValidationFailed("Set the current term first.", code="no_current_term")
        return cls, term.session_id

    @staticmethod
    async def _electives(uow: UnitOfWork, cls: SchoolClass) -> dict[UUID, Subject]:
        subjects = [await uow.academics.get_subject(s) for s in cls.subject_ids]
        return electives_of(s for s in subjects if s)

    async def _view(self, uow: UnitOfWork, cls: SchoolClass, session_id: UUID) -> ClassChoicesView:
        electives = await self._electives(uow, cls)
        roster = [e.student_id for e in await uow.academics.roster(cls.id, session_id)]
        found = await uow.academics.choices(session_id, set(roster))
        names = await uow.users.school_names(set(roster))
        combos = {
            c.id: c.name for c in await uow.academics.list_combinations(include_inactive=True)
        }
        students = []
        for student_id in roster:
            combination_id, picked = found.get(student_id, (None, set()))
            students.append(
                StudentChoiceView(
                    student_id=student_id,
                    student_name=names.get(student_id, ""),
                    combination_id=combination_id,
                    combination_name=combos.get(combination_id) if combination_id else None,
                    subject_ids=sorted(picked & set(electives)),
                )
            )
        students.sort(key=lambda s: s.student_name)
        return ClassChoicesView(
            class_id=cls.id,
            class_name=cls.name,
            session_id=session_id,
            electives=[
                ElectiveView(s.id, s.code, s.name)
                for s in sorted(electives.values(), key=lambda s: s.code)
            ],
            students=students,
        )


__all__ = [
    "ClassChoicesView",
    "CombinationView",
    "ElectiveView",
    "StudentChoiceView",
    "SubjectChoices",
    "carry_choices",
    "takers",
    "takes",
]
