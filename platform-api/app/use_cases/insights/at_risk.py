"""Students who need attention: attendance this term, the latest released results and the
marks entered so far this term, judged by the school's own thresholds and pass mark.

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
from app.domain.attendance.register import AttendanceSummary, RegisterSettings
from app.domain.identity.roles import Realm
from app.domain.insights.risk import (
    Assessment,
    CardSummary,
    Days,
    Level,
    LiveSubject,
    StudentFacts,
    Thresholds,
    assess,
    fail_cutoff,
    rank,
)
from app.domain.shared.errors import NotFound, PermissionDenied, ValidationFailed
from app.use_cases.academics.sections import scope_of
from app.use_cases.assessment.conduct import policy_of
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


async def _live(
    uow: UnitOfWork, term_id: UUID, classes: list[SchoolClass], students: set[UUID]
) -> dict[UUID, list[LiveSubject]]:
    """Each student's marks so far this term, per subject, out of the parts marked."""
    names = {s.id: s.name for s in await uow.academics.list_subjects(level=None)}
    out: dict[UUID, list[LiveSubject]] = {}
    for cls in classes:
        max_of = {c.id: c.max_score for c in await uow.assessment.components(cls.grade_level)}
        sheets = await uow.assessment.sheets(term_id=term_id, class_id=cls.id)
        marks = await uow.assessment.marks_for_sheets([sh.id for sh in sheets])
        exempt = await uow.assessment.exemptions_for_sheets([sh.id for sh in sheets])
        for sheet in sheets:
            totals: dict[UUID, tuple[Decimal, int]] = {}
            for m in marks.get(sheet.id, []):
                if m.student_id not in students or m.student_id in exempt.get(sheet.id, set()):
                    continue
                scored, out_of = totals.get(m.student_id, (Decimal(0), 0))
                totals[m.student_id] = (scored + m.score, out_of + max_of.get(m.component_id, 0))
            for student, (scored, out_of) in totals.items():
                if out_of > 0:
                    out.setdefault(student, []).append(
                        LiveSubject(names.get(sheet.subject_id, ""), scored, out_of)
                    )
    return out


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
            if cls.class_teacher_id == actor.user_id or (leader and scope.covers(cls.grade_level)):
                return [cls]
            raise PermissionDenied("For the class teacher and the section's leaders.")
        classes = await uow.academics.list_classes(level=None, include_inactive=False)
        mine = [
            c
            for c in classes
            if c.class_teacher_id == actor.user_id or (leader and scope.covers(c.grade_level))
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
            register = await uow.attendance.register_settings() or RegisterSettings()
            policy = await policy_of(uow)
            released_now = any(c.term_id == term.id for own in cards.values() for c in own)
            live = {} if released_now else await _live(uow, term.id, classes, students)
        rules = Thresholds.for_school(
            low_attendance_percent=register.low_attendance_percent,
            absence_run=register.alert_after_absences,
            pass_mark=policy.pass_mark,
            registers_per_day=register.registers_per_day,
        )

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
                    live=tuple(live.get(sid, [])),
                ),
                rules,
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
