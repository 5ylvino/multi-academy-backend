"""Students who need attention: attendance this term and the latest released results.

- A class teacher sees their own classes (or one of them with ``class_id``).
- Leaders with ``results:view_all`` see every class in their part of the school, or one class.
- Each student comes with the reasons, so the teacher can check them and act. See
  ``app.domain.insights.risk`` for the rules.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from uuid import UUID

from app.domain.academics.structure import SchoolClass
from app.domain.assessment.repositories import CardFigures
from app.domain.attendance.register import AttendanceSummary
from app.domain.identity.roles import Realm
from app.domain.insights.risk import (
    Assessment,
    CardSummary,
    Days,
    Level,
    StudentFacts,
    assess,
    fail_cutoff,
    rank,
)
from app.domain.shared.errors import NotFound, PermissionDenied, ValidationFailed
from app.use_cases.academics.sections import scope_of
from app.use_cases.shared.ports import SchoolTime, Scope, UnitOfWork, UnitOfWorkFactory
from app.use_cases.shared.principal import Principal

VIEW_ALL = "results:view_all"
RECENT_DAYS = 14
RECENT_TERMS = 3
MAX_LIMIT = 500


@dataclass(frozen=True, slots=True)
class FlagView:
    area: str
    level: str
    reason: str


@dataclass(frozen=True, slots=True)
class StudentRiskView:
    student_id: UUID
    name: str
    class_id: UUID
    class_name: str
    level: str
    flags: list[FlagView]


@dataclass(frozen=True, slots=True)
class AtRiskReport:
    term_id: UUID
    term_name: str
    as_of: date
    students_checked: int
    high: int
    medium: int
    students: list[StudentRiskView]


def _dec(value: str | None) -> Decimal | None:
    if value is None:
        return None
    try:
        return Decimal(value)
    except InvalidOperation:
        return None


def summarise(card: CardFigures, term_name: str) -> CardSummary | None:
    bands = []
    for lo_text, hi_text in card.bands:
        lo, hi = _dec(lo_text), _dec(hi_text)
        if lo is not None and hi is not None:
            bands.append((lo, hi))
    cutoff = fail_cutoff(bands)
    if cutoff is None:
        return None
    failing = []
    for name, score in card.subjects:
        value = _dec(score)
        if value is not None and value < cutoff:
            failing.append((name, value))
    return CardSummary(
        term_name=term_name,
        average=_dec(card.average),
        fail_below=cutoff,
        failing=tuple(sorted(failing, key=lambda f: f[1])),
    )


def _days(summary: AttendanceSummary | None) -> Days:
    if summary is None:
        return Days()
    return Days(
        present=summary.present,
        late=summary.late,
        absent=summary.absent,
        excused=summary.excused,
    )


class AtRisk:
    def __init__(self, *, uow_factory: UnitOfWorkFactory, school_time: SchoolTime) -> None:
        self._uow_factory = uow_factory
        self._school_time = school_time

    async def _classes(
        self, uow: UnitOfWork, actor: Principal, class_id: UUID | None
    ) -> list[SchoolClass]:
        scope = await scope_of(uow, actor)
        leader = actor.permissions.allows(VIEW_ALL)
        if class_id is not None:
            cls = await uow.academics.get_class(class_id)
            if cls is None:
                raise NotFound("Class not found.")
            if cls.class_teacher_id == actor.user_id or (leader and scope.covers(cls.school_level)):
                return [cls]
            raise PermissionDenied("For the class teacher and the section's leaders.")
        classes = await uow.academics.list_classes(level=None, include_inactive=False)
        mine = [
            c
            for c in classes
            if c.class_teacher_id == actor.user_id or (leader and scope.covers(c.school_level))
        ]
        if not mine and not leader:
            raise PermissionDenied("For class teachers and school leaders.")
        return mine

    async def report(
        self,
        actor: Principal,
        *,
        class_id: UUID | None,
        level: Level | None,
        limit: int,
    ) -> AtRiskReport:
        actor.require_realm(Realm.SCHOOL)
        tenant_id = actor.school_tenant_id
        today = (await self._school_time.now_local(tenant_id)).date()
        async with self._uow_factory(Scope.tenant(tenant_id), read_only=True) as uow:
            term = await uow.academics.current_term()
            if term is None:
                raise ValidationFailed(
                    "The school hasn't started this term yet.", code="no_current_term"
                )
            classes = await self._classes(uow, actor, class_id)
            class_of: dict[UUID, SchoolClass] = {}
            for cls in classes:
                for e in await uow.academics.roster(cls.id, term.session_id):
                    class_of.setdefault(e.student_id, cls)
            students = set(class_of)
            end = min(today, term.ends_on)
            term_days = await uow.attendance.student_summaries(students, term.starts_on, end)
            recent_days = await uow.attendance.student_summaries(
                students, max(term.starts_on, end - timedelta(days=RECENT_DAYS - 1)), end
            )
            terms = []
            for session in await uow.academics.list_sessions():
                terms.extend(await uow.academics.list_terms(session.id))
            recent_terms = sorted(
                (t for t in terms if t.starts_on <= today), key=lambda t: t.starts_on, reverse=True
            )[:RECENT_TERMS]
            order = {t.id: i for i, t in enumerate(recent_terms)}
            names_of_terms = {t.id: t.name for t in recent_terms}
            cards: dict[UUID, list[CardFigures]] = {}
            for card in await uow.assessment.card_figures(list(order), students):
                cards.setdefault(card.student_id, []).append(card)
            names = await uow.users.school_names(students)

        assessments: list[Assessment] = []
        for sid in sorted(students, key=lambda s: (names.get(s, "").casefold(), str(s))):
            own = sorted(cards.get(sid, []), key=lambda c: order[c.term_id])
            summaries = [summarise(c, names_of_terms[c.term_id]) for c in own[:2]]

            result = assess(
                StudentFacts(
                    student_id=sid,
                    term=_days(term_days.get(sid)),
                    recent=_days(recent_days.get(sid)),
                    latest=summaries[0] if summaries else None,
                    previous=summaries[1] if len(summaries) > 1 else None,
                )
            )
            if result is not None:
                assessments.append(result)
        ranked = rank(assessments)
        high = sum(1 for a in ranked if a.level is Level.HIGH)
        shown = [a for a in ranked if level is None or a.level is level]
        return AtRiskReport(
            term_id=term.id,
            term_name=term.name,
            as_of=end,
            students_checked=len(students),
            high=high,
            medium=len(ranked) - high,
            students=[
                StudentRiskView(
                    student_id=a.student_id,
                    name=names.get(a.student_id, ""),
                    class_id=class_of[a.student_id].id,
                    class_name=class_of[a.student_id].name,
                    level=a.level.value,
                    flags=[FlagView(f.area.value, f.level.value, f.reason) for f in a.flags],
                )
                for a in shown[: min(max(limit, 1), MAX_LIMIT)]
            ],
        )
