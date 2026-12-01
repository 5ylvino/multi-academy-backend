"""End-of-session promotion.

A leader with ``students:update`` in the class's section opens the class's results for the
session (the mean of each student's released term averages, against a pass mark the school
chooses), then records a decision for each student. Promoting or repeating enrols the student in
the next session; graduating or leaving doesn't. Deciding again replaces the earlier decision and
moves the enrolment it made.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from app.domain.academics.grade_levels import is_final, next_grade
from app.domain.academics.promotion import (
    MAX_BATCH,
    Outcome,
    Promotion,
    check_pass_mark,
    session_average,
    suggest,
)
from app.domain.academics.sections import SectionScope
from app.domain.academics.structure import (
    AcademicSession,
    Enrolment,
    EnrolmentStatus,
    SchoolClass,
)
from app.domain.assessment.policy import DEFAULT_PASS_MARK
from app.domain.identity.roles import Realm
from app.domain.shared.errors import Conflict, NotFound, ValidationFailed
from app.use_cases.academics.choices import carry_choices
from app.use_cases.academics.sections import scope_of
from app.use_cases.shared import audit
from app.use_cases.shared.ports import Clock, Scope, UnitOfWork, UnitOfWorkFactory
from app.use_cases.shared.principal import Principal

PERMISSION = "students:update"


@dataclass(frozen=True, slots=True)
class DecisionInput:
    student_id: UUID
    outcome: Outcome
    to_class_id: UUID | None = None
    note: str | None = None


@dataclass(frozen=True, slots=True)
class PromotionView:
    id: UUID
    student_id: UUID
    from_session_id: UUID
    from_class_id: UUID
    outcome: str
    to_session_id: UUID
    to_class_id: UUID | None
    enrolment_id: UUID | None
    average: Decimal | None
    note: str | None
    decided_by: UUID
    decided_at: datetime

    @classmethod
    def of(cls, p: Promotion) -> PromotionView:
        return cls(
            id=p.id,
            student_id=p.student_id,
            from_session_id=p.from_session_id,
            from_class_id=p.from_class_id,
            outcome=p.outcome.value,
            to_session_id=p.to_session_id,
            to_class_id=p.to_class_id,
            enrolment_id=p.enrolment_id,
            average=p.average,
            note=p.note,
            decided_by=p.decided_by,
            decided_at=p.decided_at,
        )


@dataclass(frozen=True, slots=True)
class StudentStanding:
    student_id: UUID
    name: str
    average: Decimal | None
    terms_counted: int
    suggested: str | None
    decision: PromotionView | None


@dataclass(frozen=True, slots=True)
class NextClass:
    id: UUID
    name: str


@dataclass(frozen=True, slots=True)
class PromotionSheet:
    class_id: UUID
    class_name: str
    grade_level: str
    #: The level students move up to, or None when this is the school's last level.
    next_level: str | None
    next_level_name: str | None
    #: Active classes of the next level, to pick from when promoting.
    next_classes: list[NextClass]
    session_id: UUID
    session_name: str
    pass_mark: Decimal
    students: list[StudentStanding]


async def _session(uow: UnitOfWork, session_id: UUID, field: str) -> AcademicSession:
    session = await uow.academics.get_session(session_id)
    if session is None:
        raise NotFound("Session not found.", details={"field": field})
    return session


async def _averages(
    uow: UnitOfWork, session_id: UUID, students: set[UUID]
) -> dict[UUID, list[Decimal]]:
    terms = [t.id for t in await uow.academics.list_terms(session_id)]
    out: dict[UUID, list[Decimal]] = {s: [] for s in students}
    for card in await uow.assessment.released_cards(terms, students):
        value = card.data.get("average")
        if value is not None and card.student_id in out:
            out[card.student_id].append(Decimal(value))
    return out


class Promotions:
    def __init__(self, *, uow_factory: UnitOfWorkFactory, clock: Clock) -> None:
        self._uow_factory = uow_factory
        self._clock = clock

    async def sheet(
        self, actor: Principal, *, class_id: UUID, session_id: UUID, pass_mark: Decimal | None
    ) -> PromotionSheet:
        """``pass_mark`` left out uses the school's own from its results settings."""
        actor.require_realm(Realm.SCHOOL)
        actor.require(PERMISSION)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            if pass_mark is None:
                policy = await uow.assessment.policy()
                pass_mark = policy.pass_mark if policy else DEFAULT_PASS_MARK
            mark = check_pass_mark(pass_mark)
            cls = await uow.academics.get_class(class_id)
            if cls is None:
                raise NotFound("Class not found.")
            (await scope_of(uow, actor)).require(cls.grade_level)
            session = await _session(uow, session_id, "session_id")
            roster = {e.student_id for e in await uow.academics.roster(cls.id, session.id)}
            decided = {
                p.student_id: p for p in await uow.academics.promotions_from(cls.id, session.id)
            }
            students = roster | set(decided)
            averages = await _averages(uow, session.id, students)
            names = await uow.users.school_names(students)
            levels = await uow.sections.grade_levels()
            following = next_grade(levels, cls.grade_level)
            next_classes = (
                [
                    NextClass(c.id, c.name)
                    for c in sorted(
                        await uow.academics.list_classes(
                            level=following.code, include_inactive=False
                        ),
                        key=lambda c: c.code,
                    )
                ]
                if following
                else []
            )
        final = is_final(levels, cls.grade_level)
        lines = []
        for student_id in students:
            avg = session_average(averages.get(student_id, []))
            outcome = suggest(avg, mark)
            if outcome is Outcome.PROMOTE and final:
                outcome = Outcome.GRADUATE
            record = decided.get(student_id)
            lines.append(
                StudentStanding(
                    student_id=student_id,
                    name=names.get(student_id, ""),
                    average=avg,
                    terms_counted=len(averages.get(student_id, [])),
                    suggested=outcome.value if outcome else None,
                    decision=PromotionView.of(record) if record else None,
                )
            )
        lines.sort(key=lambda s: (s.name.lower(), str(s.student_id)))
        return PromotionSheet(
            class_id=cls.id,
            class_name=cls.name,
            grade_level=cls.grade_level,
            next_level=following.code if following else None,
            next_level_name=following.name if following else None,
            next_classes=next_classes,
            session_id=session.id,
            session_name=session.name,
            pass_mark=mark,
            students=lines,
        )

    async def decide(
        self,
        actor: Principal,
        *,
        class_id: UUID,
        from_session_id: UUID,
        to_session_id: UUID,
        decisions: list[DecisionInput],
    ) -> list[PromotionView]:
        actor.require_realm(Realm.SCHOOL)
        actor.require(PERMISSION)
        if not decisions:
            raise ValidationFailed(
                "Decide for at least one student.", details={"field": "decisions"}
            )
        if len(decisions) > MAX_BATCH:
            raise ValidationFailed(
                f"Decide for at most {MAX_BATCH} students at a time.",
                details={"field": "decisions"},
            )
        if len({d.student_id for d in decisions}) != len(decisions):
            raise ValidationFailed("Each student appears once.", details={"field": "decisions"})
        tenant_id = actor.school_tenant_id
        async with self._uow_factory(Scope.tenant(tenant_id)) as uow:
            source = await uow.academics.get_class(class_id, for_update=True)
            if source is None:
                raise NotFound("Class not found.")
            scope = await scope_of(uow, actor)
            scope.require(source.grade_level)
            old = await _session(uow, from_session_id, "from_session_id")
            new = await _session(uow, to_session_id, "to_session_id")
            if new.starts_on <= old.starts_on:
                raise ValidationFailed(
                    "Promote into a later session.", details={"field": "to_session_id"}
                )
            roster = {e.student_id for e in await uow.academics.roster(source.id, old.id)}
            missing = [d.student_id for d in decisions if d.student_id not in roster]
            if missing:
                raise ValidationFailed(
                    "Some students aren't in this class for the session.",
                    details={"field": "decisions", "student_ids": [str(s) for s in missing]},
                )
            targets = await self._targets(uow, scope, source, decisions)
            await self._check_levels(uow, source, decisions, targets)
            averages = await _averages(uow, old.id, {d.student_id for d in decisions})
            names = await uow.users.school_names({d.student_id for d in decisions})
            now = self._clock.now()
            done: list[Promotion] = []
            # Departures first, so the places they free count for arrivals in the same batch.
            for d in sorted(decisions, key=lambda x: (x.outcome.enrols, str(x.student_id))):
                record = await self._decide_one(
                    uow,
                    actor,
                    d,
                    source=source,
                    old=old,
                    new=new,
                    targets=targets,
                    average=session_average(averages.get(d.student_id, [])),
                    name=names.get(d.student_id, "A student"),
                    now=now,
                )
                done.append(record)
            await uow.commit()
        return [PromotionView.of(p) for p in done]

    @staticmethod
    async def _check_levels(
        uow: UnitOfWork,
        source: SchoolClass,
        decisions: list[DecisionInput],
        targets: dict[UUID, SchoolClass],
    ) -> None:
        """Promotion goes to a later level and repeating stays on the same level."""
        order = {g.code: g.ordinal for g in await uow.sections.grade_levels(include_inactive=True)}
        here = order.get(source.grade_level, 0)
        for d in decisions:
            target = targets.get(d.to_class_id) if d.to_class_id else source
            if target is None or not d.outcome.enrols:
                continue
            there = order.get(target.grade_level, 0)
            if d.outcome is Outcome.PROMOTE and there <= here:
                raise ValidationFailed(
                    "Promote into a class of a later level.",
                    details={"field": "to_class_id", "student_id": str(d.student_id)},
                    code="not_a_later_level",
                )
            if d.outcome is Outcome.REPEAT and there != here:
                raise ValidationFailed(
                    "A student who repeats stays on the same level.",
                    details={"field": "to_class_id", "student_id": str(d.student_id)},
                    code="not_the_same_level",
                )

    @staticmethod
    async def _targets(
        uow: UnitOfWork, scope: SectionScope, source: SchoolClass, decisions: list[DecisionInput]
    ) -> dict[UUID, SchoolClass]:
        """The classes students go to, locked in a fixed order so capacity checks hold."""
        targets: dict[UUID, SchoolClass] = {source.id: source}
        wanted = {d.to_class_id for d in decisions if d.to_class_id and d.to_class_id != source.id}
        for target_id in sorted(wanted, key=str):
            target = await uow.academics.get_class(target_id, for_update=True)
            if target is None or not target.active:
                raise ValidationFailed(
                    "Pick an active class for next session.", details={"field": "to_class_id"}
                )
            scope.require(target.grade_level)
            targets[target_id] = target
        return targets

    async def _decide_one(
        self,
        uow: UnitOfWork,
        actor: Principal,
        d: DecisionInput,
        *,
        source: SchoolClass,
        old: AcademicSession,
        new: AcademicSession,
        targets: dict[UUID, SchoolClass],
        average: Decimal | None,
        name: str,
        now: datetime,
    ) -> Promotion:
        record = await uow.academics.get_promotion(d.student_id, old.id, for_update=True)
        if record is not None and record.to_session_id != new.id:
            raise Conflict(
                f"{name} was already decided into another session.",
                code="decided_elsewhere",
                details={"student_id": str(d.student_id)},
            )
        if record is None:
            record = Promotion.decide(
                tenant_id=source.tenant_id,
                student_id=d.student_id,
                from_session_id=old.id,
                from_class_id=source.id,
                outcome=d.outcome,
                to_session_id=new.id,
                to_class_id=d.to_class_id,
                average=average,
                note=d.note,
                by=actor.user_id,
                now=now,
            )
            previous = None
            created = True
        else:
            previous = record.enrolment_id
            record.redecide(
                outcome=d.outcome,
                to_class_id=d.to_class_id,
                average=average,
                note=d.note,
                by=actor.user_id,
                now=now,
            )
            created = False
        current = await uow.academics.active_enrolment(d.student_id, new.id)
        if previous is not None and current is not None and current.id == previous:
            if d.outcome.enrols and current.class_id == record.to_class_id:
                record.enrolment_id = current.id  # unchanged: same class as before
            else:
                current.status = EnrolmentStatus.WITHDRAWN
                await uow.academics.save_enrolment(current)
                current = None
        if d.outcome.enrols and record.enrolment_id is None:
            target = targets[record.to_class_id] if record.to_class_id else source
            if current is not None:
                if current.class_id != target.id:
                    raise Conflict(
                        f"{name} is already enrolled in another class for {new.name}.",
                        code="already_enrolled",
                        details={"student_id": str(d.student_id)},
                    )
                record.enrolment_id = current.id
            else:
                if not target.has_room(
                    await uow.academics.count_active_in_class(target.id, new.id)
                ):
                    raise Conflict(
                        f"{target.name} is full for {new.name}.",
                        code="class_full",
                        details={"class_id": str(target.id)},
                    )
                enrolment = Enrolment.create(
                    tenant_id=source.tenant_id,
                    student_id=d.student_id,
                    class_id=target.id,
                    session_id=new.id,
                    now=now,
                )
                await uow.academics.add_enrolment(enrolment)
                record.enrolment_id = enrolment.id
                await carry_choices(
                    uow,
                    student_id=d.student_id,
                    old_session=old.id,
                    new_session=new.id,
                    cls=target,
                )
        if created:
            await uow.academics.add_promotion(record)
        else:
            await uow.academics.save_promotion(record)
        uow.audit(
            audit.by(
                actor,
                "academics.promotion_decided",
                target_type="student",
                target_id=d.student_id,
                outcome=record.outcome.value,
                from_class_id=str(source.id),
                from_session_id=str(old.id),
                to_session_id=str(new.id),
                to_class_id=str(record.to_class_id) if record.to_class_id else None,
                average=str(average) if average is not None else None,
                replaced=not created,
            )
        )
        return record


__all__ = [
    "DecisionInput",
    "PromotionSheet",
    "PromotionView",
    "Promotions",
    "StudentStanding",
]
