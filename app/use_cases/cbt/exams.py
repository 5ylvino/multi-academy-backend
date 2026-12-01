"""Drafting, opening and overseeing exams, and the results teachers see.

Opening an exam freezes each question as it stands into the paper, tells the students in its
classes, and from then on the paper can't change. Results include an item analysis (how many got
each question right and which options were picked), so teachers can spot a bad question or a
topic the class hasn't understood.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from app.domain.academics.sections import SectionFeature
from app.domain.academics.structure import SchoolClass, Term
from app.domain.cbt.attempts import Attempt, AttemptStatus
from app.domain.cbt.exams import Exam, ExamItem, ExamKind, ExamStatus, ResultsPolicy
from app.domain.cbt.questions import QuestionStatus, check_points
from app.domain.communication.inbox import Notification, NotificationKind
from app.domain.identity.roles import Realm
from app.domain.shared.errors import NotFound, PermissionDenied, ValidationFailed
from app.domain.shared.ids import new_id
from app.domain.shared.value_objects import Page
from app.use_cases.academics.choices import takers
from app.use_cases.academics.sections import require_feature, scope_of
from app.use_cases.cbt.common import (
    MANAGE,
    exam_classes,
    is_leader,
    may_edit,
    may_oversee,
    subject_of,
    teaches,
)
from app.use_cases.shared import audit
from app.use_cases.shared.ports import Clock, Scope, UnitOfWork, UnitOfWorkFactory
from app.use_cases.shared.principal import Principal


@dataclass(frozen=True, slots=True)
class ExamInput:
    title: str
    instructions: str | None
    class_ids: frozenset[UUID]
    kind: ExamKind
    duration_minutes: int
    opens_at: datetime
    closes_at: datetime
    max_attempts: int = 1
    shuffle_questions: bool = True
    shuffle_options: bool = True
    results_policy: ResultsPolicy = ResultsPolicy.ON_RELEASE


@dataclass(frozen=True, slots=True)
class ItemInput:
    question_id: UUID
    points: Decimal | None = None


@dataclass(frozen=True, slots=True)
class ExamItemView:
    id: UUID
    number: int
    question_id: UUID
    points: Decimal
    kind: str
    prompt: str
    options: list[dict[str, str]]
    answer: list[str]
    explanation: str | None
    frozen: bool


@dataclass(frozen=True, slots=True)
class ExamView:
    id: UUID
    title: str
    instructions: str | None
    subject_id: UUID
    grade_level: str
    class_ids: list[UUID]
    term_id: UUID | None
    kind: str
    duration_minutes: int
    opens_at: datetime
    closes_at: datetime
    max_attempts: int
    shuffle_questions: bool
    shuffle_options: bool
    results_policy: str
    status: str
    created_by: UUID
    created_at: datetime
    published_by: UUID | None
    published_at: datetime | None
    results_released_at: datetime | None
    question_count: int
    total_points: Decimal
    items: list[ExamItemView] = field(default_factory=list)

    @classmethod
    def of(cls, e: Exam, items: list[ExamItemView], *, with_items: bool = True) -> ExamView:
        return cls(
            id=e.id,
            title=e.title,
            instructions=e.instructions,
            subject_id=e.subject_id,
            grade_level=e.grade_level,
            class_ids=sorted(e.class_ids),
            term_id=e.term_id,
            kind=e.kind.value,
            duration_minutes=e.duration_minutes,
            opens_at=e.opens_at,
            closes_at=e.closes_at,
            max_attempts=e.max_attempts,
            shuffle_questions=e.shuffle_questions,
            shuffle_options=e.shuffle_options,
            results_policy=e.results_policy.value,
            status=e.status.value,
            created_by=e.created_by,
            created_at=e.created_at,
            published_by=e.published_by,
            published_at=e.published_at,
            results_released_at=e.results_released_at,
            question_count=len(items),
            total_points=sum((i.points for i in items), Decimal("0")),
            items=items if with_items else [],
        )


@dataclass(frozen=True, slots=True)
class StudentResult:
    student_id: UUID
    full_name: str
    class_id: UUID
    status: str  # not_started, in_progress, submitted
    attempts: int
    score: Decimal | None
    max_score: Decimal | None
    percent: Decimal | None
    submitted_at: datetime | None
    auto_submitted: bool
    attempt_id: UUID | None


@dataclass(frozen=True, slots=True)
class ItemStats:
    item_id: UUID
    number: int
    answered: int
    correct: int
    percent_correct: Decimal | None
    option_picks: dict[str, int]


@dataclass(frozen=True, slots=True)
class ExamResults:
    exam_id: UUID
    students: list[StudentResult]
    sat: int
    expected: int
    average_percent: Decimal | None
    highest_percent: Decimal | None
    lowest_percent: Decimal | None
    items: list[ItemStats]


def _percent(part: int, whole: int) -> Decimal | None:
    return (Decimal(part) * 100 / whole).quantize(Decimal("0.01")) if whole else None


def best_attempt(attempts: list[Attempt]) -> Attempt | None:
    """The highest-scoring submitted attempt (the earliest on a tie); else the open one."""
    done = [a for a in attempts if a.status is AttemptStatus.SUBMITTED]
    if done:
        return max(done, key=lambda a: (a.score or Decimal(0), -a.attempt_no))
    return next((a for a in attempts if a.status is AttemptStatus.IN_PROGRESS), None)


async def item_views(uow: UnitOfWork, items: list[ExamItem]) -> list[ExamItemView]:
    """Frozen items show what was frozen; draft items show the bank question as it is now."""
    live = await uow.cbt.questions({i.question_id for i in items if i.content is None})
    out = []
    for n, item in enumerate(items, start=1):
        content = item.content or (
            live[item.question_id].content if item.question_id in live else None
        )
        if content is None:
            continue
        c = content.to_json()
        out.append(
            ExamItemView(
                id=item.id,
                number=n,
                question_id=item.question_id,
                points=item.points,
                kind=c["kind"],
                prompt=c["prompt"],
                options=c["options"],
                answer=c["answer"],
                explanation=c["explanation"],
                frozen=item.content is not None,
            )
        )
    return out


async def session_for(uow: UnitOfWork, exam: Exam) -> UUID | None:
    term: Term | None = None
    if exam.term_id is not None:
        term = await uow.academics.get_term(exam.term_id)
    if term is None:
        term = await uow.academics.current_term()
    return term.session_id if term else None


class CbtExams:
    def __init__(self, *, uow_factory: UnitOfWorkFactory, clock: Clock) -> None:
        self._uow_factory = uow_factory
        self._clock = clock

    # ---- drafting --------------------------------------------------------------------------------

    async def create(self, actor: Principal, *, subject_id: UUID, data: ExamInput) -> ExamView:
        actor.require_realm(Realm.SCHOOL)
        actor.require(MANAGE)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            subject = await subject_of(uow, subject_id)
            level = subject.grade_level
            await self._check_classes(uow, actor, subject.id, level, data.class_ids)
            term = await uow.academics.current_term()
            exam = Exam.draft(
                tenant_id=actor.school_tenant_id,
                title=data.title,
                instructions=data.instructions,
                subject_id=subject.id,
                grade_level=level,
                class_ids=data.class_ids,
                term_id=term.id if term else None,
                kind=data.kind,
                duration_minutes=data.duration_minutes,
                opens_at=data.opens_at,
                closes_at=data.closes_at,
                max_attempts=data.max_attempts,
                shuffle_questions=data.shuffle_questions,
                shuffle_options=data.shuffle_options,
                results_policy=data.results_policy,
                by=actor.user_id,
                now=self._clock.now(),
            )
            await uow.cbt.add_exam(exam)
            uow.audit(
                audit.by(
                    actor,
                    "cbt.exam_created",
                    target_type="cbt_exam",
                    target_id=exam.id,
                    title=exam.title,
                    kind=exam.kind.value,
                )
            )
            await uow.commit()
        return ExamView.of(exam, [])

    async def update(self, actor: Principal, exam_id: UUID, data: ExamInput) -> ExamView:
        actor.require_realm(Realm.SCHOOL)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            exam = await self._exam(uow, exam_id, for_update=True)
            await may_edit(uow, actor, exam)
            await self._check_classes(uow, actor, exam.subject_id, exam.grade_level, data.class_ids)
            if data.kind is not exam.kind:
                raise ValidationFailed("The kind of exam can't change.", details={"field": "kind"})
            exam.revise(
                title=data.title,
                instructions=data.instructions,
                class_ids=data.class_ids,
                duration_minutes=data.duration_minutes,
                opens_at=data.opens_at,
                closes_at=data.closes_at,
                max_attempts=data.max_attempts,
                shuffle_questions=data.shuffle_questions,
                shuffle_options=data.shuffle_options,
                results_policy=data.results_policy,
            )
            await uow.cbt.save_exam(exam)
            uow.audit(
                audit.by(actor, "cbt.exam_updated", target_type="cbt_exam", target_id=exam.id)
            )
            items = await item_views(uow, await uow.cbt.items(exam.id))
            await uow.commit()
        return ExamView.of(exam, items)

    async def set_items(self, actor: Principal, exam_id: UUID, items: list[ItemInput]) -> ExamView:
        """Replace the paper's questions, in order. Points default to each question's own."""
        actor.require_realm(Realm.SCHOOL)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            exam = await self._exam(uow, exam_id, for_update=True)
            await may_edit(uow, actor, exam)
            questions = await uow.cbt.questions({i.question_id for i in items})
            paper: list[ExamItem] = []
            for position, item in enumerate(items, start=1):
                q = questions.get(item.question_id)
                if q is None or q.subject_id != exam.subject_id:
                    raise ValidationFailed(
                        "A question isn't in this subject's bank.",
                        code="question_not_in_bank",
                        details={"question_id": str(item.question_id)},
                    )
                if q.status is QuestionStatus.RETIRED:
                    raise ValidationFailed(
                        "A question has been retired.",
                        code="question_retired",
                        details={"question_id": str(q.id)},
                    )
                paper.append(
                    ExamItem(
                        id=new_id(),
                        position=position,
                        question_id=q.id,
                        points=check_points(item.points) if item.points is not None else q.points,
                    )
                )
            exam.check_items(paper)
            await uow.cbt.replace_items(exam.id, paper)
            exam.version += 1
            await uow.cbt.save_exam(exam)
            uow.audit(
                audit.by(
                    actor,
                    "cbt.exam_questions_set",
                    target_type="cbt_exam",
                    target_id=exam.id,
                    questions=len(paper),
                )
            )
            views = await item_views(uow, await uow.cbt.items(exam.id))
            await uow.commit()
        return ExamView.of(exam, views)

    # ---- reading ---------------------------------------------------------------------------------

    async def get(self, actor: Principal, exam_id: UUID) -> ExamView:
        actor.require_realm(Realm.SCHOOL)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            exam = await self._exam(uow, exam_id)
            await may_oversee(uow, actor, exam)
            items = await item_views(uow, await uow.cbt.items(exam.id))
        return ExamView.of(exam, items)

    async def list_exams(
        self,
        actor: Principal,
        *,
        subject_id: UUID | None,
        status: ExamStatus | None,
        cursor: str | None,
        limit: int,
    ) -> Page[ExamView]:
        """Leaders see every exam in their section; teachers see exams for classes they teach."""
        actor.require_realm(Realm.SCHOOL)
        actor.require(MANAGE)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            scope = await scope_of(uow, actor)
            leader = is_leader(actor)
            classes = None if leader else await uow.academics.classes_taught_by(actor.user_id)
            page = await uow.cbt.list_exams(
                class_ids=classes,
                subject_id=subject_id,
                status=status,
                levels=scope.level_filter(),
                cursor=cursor,
                limit=max(1, min(limit, 100)),
            )
            views = []
            for exam in page.items:
                items = await uow.cbt.items(exam.id)
                views.append(ExamView.of(exam, await item_views(uow, items), with_items=False))
        return Page(items=views, next_cursor=page.next_cursor)

    # ---- opening and closing ---------------------------------------------------------------------

    async def publish(self, actor: Principal, exam_id: UUID) -> ExamView:
        actor.require_realm(Realm.SCHOOL)
        now = self._clock.now()
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            exam = await self._exam(uow, exam_id, for_update=True)
            await may_edit(uow, actor, exam)
            if exam.kind is not ExamKind.PRACTICE and not is_leader(actor):
                raise PermissionDenied(
                    "A school leader opens tests and exams.", code="leader_publishes"
                )
            await require_feature(uow, exam.grade_level, SectionFeature.CBT)
            items = await uow.cbt.items(exam.id)
            bank = await uow.cbt.questions({i.question_id for i in items})
            frozen = []
            for item in items:
                q = bank.get(item.question_id)
                if q is None or q.status is QuestionStatus.RETIRED:
                    raise ValidationFailed(
                        "A question on the paper has been retired. Replace it first.",
                        code="question_retired",
                        details={"question_id": str(item.question_id)},
                    )
                frozen.append(
                    ExamItem(
                        id=item.id,
                        position=item.position,
                        question_id=item.question_id,
                        points=item.points,
                        content=q.content,
                    )
                )
            exam.publish(by=actor.user_id, now=now, items=frozen)
            # Items first: the database refuses item changes once the exam isn't a draft.
            await uow.cbt.freeze_items(exam.id, frozen)
            await uow.cbt.save_exam(exam)
            await uow.communication.notify(await self._notices(uow, exam, now))
            uow.audit(
                audit.by(
                    actor,
                    "cbt.exam_published",
                    target_type="cbt_exam",
                    target_id=exam.id,
                    questions=len(frozen),
                    opens_at=exam.opens_at.isoformat(),
                )
            )
            views = await item_views(uow, frozen)
            await uow.commit()
        return ExamView.of(exam, views)

    async def cancel(self, actor: Principal, exam_id: UUID) -> ExamView:
        return await self._change(
            actor, exam_id, "cbt.exam_cancelled", lambda e, now: e.cancel(now)
        )

    async def close_now(self, actor: Principal, exam_id: UUID) -> ExamView:
        return await self._change(
            actor, exam_id, "cbt.exam_closed_early", lambda e, now: e.close_now(now)
        )

    async def release_results(self, actor: Principal, exam_id: UUID) -> ExamView:
        actor.require_realm(Realm.SCHOOL)
        now = self._clock.now()
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            exam = await self._exam(uow, exam_id, for_update=True)
            await may_oversee(uow, actor, exam)
            actor.require(MANAGE)
            exam.release_results(now)
            await uow.cbt.save_exam(exam)
            notices: list[Notification] = []
            sat = {
                a.student_id
                for a in await uow.cbt.attempts_for_exam(exam.id)
                if a.status is AttemptStatus.SUBMITTED
            }
            for student_id in sorted(sat):
                readers = [student_id] + [
                    g.parent_id for g in await uow.guardians.guardians_of(student_id)
                ]
                notices += [
                    Notification.new(
                        tenant_id=exam.tenant_id,
                        user_id=reader,
                        kind=NotificationKind.GENERAL,
                        title=f"Results are out: {exam.title}",
                        body="Open it to see the score and the right answers.",
                        link_type="cbt_exam",
                        link_id=exam.id,
                        now=now,
                    )
                    for reader in readers
                ]
            await uow.communication.notify(notices)
            uow.audit(
                audit.by(actor, "cbt.results_released", target_type="cbt_exam", target_id=exam.id)
            )
            views = await item_views(uow, await uow.cbt.items(exam.id))
            await uow.commit()
        return ExamView.of(exam, views)

    # ---- results ---------------------------------------------------------------------------------

    async def results(self, actor: Principal, exam_id: UUID) -> ExamResults:
        actor.require_realm(Realm.SCHOOL)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            exam = await self._exam(uow, exam_id)
            await may_oversee(uow, actor, exam)
            session_id = await session_for(uow, exam)
            roster: dict[UUID, UUID] = {}
            if session_id is not None:
                subject = await uow.academics.get_subject(exam.subject_id)
                for cls in await exam_classes(uow, exam):
                    in_class = {
                        e.student_id for e in await uow.academics.roster(cls.id, session_id)
                    }
                    for student_id in sorted(await takers(uow, subject, in_class, session_id)):
                        roster.setdefault(student_id, cls.id)
            attempts = await uow.cbt.attempts_for_exam(exam.id)
            items = await uow.cbt.items(exam.id)
            by_student: dict[UUID, list[Attempt]] = {}
            for a in attempts:
                by_student.setdefault(a.student_id, []).append(a)
                roster.setdefault(a.student_id, next(iter(sorted(exam.class_ids))))
            names = await uow.users.school_names(set(roster))
        rows: list[StudentResult] = []
        percents: list[Decimal] = []
        counted: list[Attempt] = []
        for student_id, class_id in roster.items():
            mine = by_student.get(student_id, [])
            best = best_attempt(mine)
            if best is not None and best.status is AttemptStatus.SUBMITTED:
                counted.append(best)
                if best.percent is not None:
                    percents.append(best.percent)
            rows.append(
                StudentResult(
                    student_id=student_id,
                    full_name=names.get(student_id, ""),
                    class_id=class_id,
                    status=best.status.value if best else "not_started",
                    attempts=len(mine),
                    score=best.score if best else None,
                    max_score=best.max_score if best else None,
                    percent=best.percent if best else None,
                    submitted_at=best.submitted_at if best else None,
                    auto_submitted=best.auto_submitted if best else False,
                    attempt_id=best.id if best else None,
                )
            )
        rows.sort(key=lambda r: (r.percent is None, -(r.percent or 0), r.full_name))
        return ExamResults(
            exam_id=exam.id,
            students=rows,
            sat=len(counted),
            expected=len(roster),
            average_percent=(
                (sum(percents, Decimal(0)) / len(percents)).quantize(Decimal("0.01"))
                if percents
                else None
            ),
            highest_percent=max(percents) if percents else None,
            lowest_percent=min(percents) if percents else None,
            items=self._item_stats(items, counted),
        )

    @staticmethod
    def _item_stats(items: list[ExamItem], attempts: list[Attempt]) -> list[ItemStats]:
        out = []
        for n, item in enumerate(items, start=1):
            key = str(item.id)
            answered = correct = 0
            picks: Counter[str] = Counter()
            for a in attempts:
                response: Any = a.answers.get(key)
                if response not in (None, "", []):
                    answered += 1
                    if isinstance(response, list):
                        picks.update(response)
                if Decimal(a.marks.get(key, "0")) > 0:
                    correct += 1
            out.append(
                ItemStats(
                    item_id=item.id,
                    number=n,
                    answered=answered,
                    correct=correct,
                    percent_correct=_percent(correct, len(attempts)),
                    option_picks=dict(sorted(picks.items())),
                )
            )
        return out

    # ---- helpers ---------------------------------------------------------------------------------

    async def _change(self, actor: Principal, exam_id: UUID, action: str, apply: Any) -> ExamView:
        actor.require_realm(Realm.SCHOOL)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            exam = await self._exam(uow, exam_id, for_update=True)
            await may_edit(uow, actor, exam)
            if (
                exam.kind is not ExamKind.PRACTICE
                and exam.status is ExamStatus.PUBLISHED
                and not is_leader(actor)
            ):
                raise PermissionDenied("A school leader changes an open test.")
            apply(exam, self._clock.now())
            await uow.cbt.save_exam(exam)
            uow.audit(audit.by(actor, action, target_type="cbt_exam", target_id=exam.id))
            views = await item_views(uow, await uow.cbt.items(exam.id))
            await uow.commit()
        return ExamView.of(exam, views)

    @staticmethod
    async def _exam(uow: UnitOfWork, exam_id: UUID, *, for_update: bool = False) -> Exam:
        exam = await uow.cbt.get_exam(exam_id, for_update=for_update)
        if exam is None:
            raise NotFound("Exam not found.")
        return exam

    @staticmethod
    async def _check_classes(
        uow: UnitOfWork,
        actor: Principal,
        subject_id: UUID,
        level: str,
        class_ids: frozenset[UUID],
    ) -> None:
        (await scope_of(uow, actor)).require(level)
        await require_feature(uow, level, SectionFeature.CBT)
        leader = is_leader(actor)
        for class_id in class_ids:
            cls: SchoolClass | None = await uow.academics.get_class(class_id)
            if cls is None:
                raise NotFound("Class not found.", details={"class_id": str(class_id)})
            if cls.grade_level != level or subject_id not in cls.subject_ids:
                raise ValidationFailed(
                    f"{cls.name} doesn't take this subject.",
                    code="class_without_subject",
                    details={"class_id": str(class_id)},
                )
            if not leader and not await teaches(uow, actor.user_id, cls, subject_id):
                raise PermissionDenied(
                    f"You don't teach this subject in {cls.name}.", code="not_your_subject"
                )

    @staticmethod
    async def _notices(uow: UnitOfWork, exam: Exam, now: datetime) -> list[Notification]:
        session_id = await session_for(uow, exam)
        if session_id is None:
            return []
        students: set[UUID] = set()
        for class_id in exam.class_ids:
            students |= {e.student_id for e in await uow.academics.roster(class_id, session_id)}
        students = await takers(
            uow, await uow.academics.get_subject(exam.subject_id), students, session_id
        )
        tenant = await uow.tenants.get(exam.tenant_id)
        zone = ZoneInfo(tenant.timezone if tenant else "Africa/Lagos")
        when = exam.opens_at.astimezone(zone).strftime("%d %b %Y, %H:%M")
        return [
            Notification.new(
                tenant_id=exam.tenant_id,
                user_id=student_id,
                kind=NotificationKind.GENERAL,
                title=f"New {exam.kind.value}: {exam.title}",
                body=f"Opens {when}. You'll have {exam.duration_minutes} minutes.",
                link_type="cbt_exam",
                link_id=exam.id,
                now=now,
            )
            for student_id in sorted(students)
        ]
