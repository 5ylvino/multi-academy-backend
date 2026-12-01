"""Sitting an exam: the student's list, starting or resuming an attempt, saving answers as they
go, submitting, and reviewing once results are visible.

The paper never carries the right answers while it can still be answered. The server keeps the
clock: an attempt left open past its deadline is submitted with the answers saved so far, either
the next time the student opens it or by the worker's sweep.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from app.domain.academics.sections import SectionFeature
from app.domain.cbt.attempts import Attempt, AttemptStatus
from app.domain.cbt.exams import Exam, ExamItem, ExamStatus
from app.domain.identity.roles import Realm, SchoolRole
from app.domain.shared.errors import Conflict, NotFound, PermissionDenied, ValidationFailed
from app.use_cases.academics.choices import takes
from app.use_cases.academics.sections import require_feature
from app.use_cases.cbt.common import READ, TAKE, may_oversee
from app.use_cases.cbt.exams import best_attempt, session_for
from app.use_cases.identity.guardians import is_guardian_or_self
from app.use_cases.shared import audit
from app.use_cases.shared.ports import (
    Clock,
    Scope,
    SecretGenerator,
    UnitOfWork,
    UnitOfWorkFactory,
)
from app.use_cases.shared.principal import Principal

MAX_ANSWERS_PER_SAVE = 200


@dataclass(frozen=True, slots=True)
class MyExam:
    exam_id: UUID
    title: str
    subject_id: UUID
    kind: str
    duration_minutes: int
    opens_at: datetime
    closes_at: datetime
    state: str  # upcoming, open, closed
    attempts_used: int
    attempts_allowed: int
    can_start: bool
    in_progress_attempt_id: UUID | None
    results_visible: bool
    score: Decimal | None
    max_score: Decimal | None
    percent: Decimal | None


@dataclass(frozen=True, slots=True)
class PaperQuestion:
    item_id: UUID
    number: int
    kind: str
    prompt: str
    options: list[dict[str, str]]
    points: Decimal
    answer: Any


@dataclass(frozen=True, slots=True)
class Paper:
    attempt_id: UUID
    exam_id: UUID
    title: str
    instructions: str | None
    attempt_no: int
    started_at: datetime
    deadline_at: datetime
    seconds_left: int
    questions: list[PaperQuestion]


@dataclass(frozen=True, slots=True)
class SaveResult:
    saved: int
    answered: int
    seconds_left: int


@dataclass(frozen=True, slots=True)
class ReviewQuestion:
    item_id: UUID
    number: int
    kind: str
    prompt: str
    options: list[dict[str, str]]
    points: Decimal
    your_answer: Any
    right_answer: list[str]
    explanation: str | None
    marks: Decimal


@dataclass(frozen=True, slots=True)
class AttemptResult:
    attempt_id: UUID
    exam_id: UUID
    status: str
    submitted_at: datetime | None
    auto_submitted: bool
    results_visible: bool
    score: Decimal | None
    max_score: Decimal | None
    percent: Decimal | None
    questions: list[ReviewQuestion]


def _require_student(actor: Principal) -> None:
    """``cbt:take`` as granted: staff hold ``cbt:manage``, which would otherwise imply it."""
    if TAKE not in actor.permissions.grants:
        raise PermissionDenied("Only students sit tests.", code="students_only")


def _state(exam: Exam, now: datetime) -> str:
    if now < exam.opens_at:
        return "upcoming"
    return "open" if now < exam.closes_at else "closed"


class CbtTaking:
    def __init__(
        self, *, uow_factory: UnitOfWorkFactory, clock: Clock, secrets: SecretGenerator
    ) -> None:
        self._uow_factory = uow_factory
        self._clock = clock
        self._secrets = secrets

    # ---- the student's list ----------------------------------------------------------------------

    async def exams_for(self, actor: Principal, student_id: UUID | None = None) -> list[MyExam]:
        """A student's published exams; a parent passes their child's id."""
        actor.require_realm(Realm.SCHOOL)
        student_id = student_id or actor.user_id
        now = self._clock.now()
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            await self._may_see(uow, actor, student_id)
            term = await uow.academics.current_term()
            class_id = (
                await uow.academics.class_of_student(student_id, term.session_id) if term else None
            )
            if class_id is None:
                return []
            page = await uow.cbt.list_exams(
                class_ids={class_id},
                subject_id=None,
                status=ExamStatus.PUBLISHED,
                levels=None,
                cursor=None,
                limit=100,
            )
            exams = [
                e
                for e in page.items
                if term is not None
                and await takes(
                    uow, await uow.academics.get_subject(e.subject_id), student_id, term.session_id
                )
            ]
            attempts = await uow.cbt.attempts_by_student(student_id, {e.id for e in exams})
        mine: dict[UUID, list[Attempt]] = {}
        for a in attempts:
            mine.setdefault(a.exam_id, []).append(a)
        out = []
        for exam in sorted(exams, key=lambda e: e.opens_at, reverse=True):
            tries = mine.get(exam.id, [])
            open_one = next((a for a in tries if a.status is AttemptStatus.IN_PROGRESS), None)
            best = best_attempt(tries)
            submitted = any(a.status is AttemptStatus.SUBMITTED for a in tries)
            visible = exam.results_visible(now, submitted=submitted)
            done = best if best is not None and best.status is AttemptStatus.SUBMITTED else None
            out.append(
                MyExam(
                    exam_id=exam.id,
                    title=exam.title,
                    subject_id=exam.subject_id,
                    kind=exam.kind.value,
                    duration_minutes=exam.duration_minutes,
                    opens_at=exam.opens_at,
                    closes_at=exam.closes_at,
                    state=_state(exam, now),
                    attempts_used=len(tries),
                    attempts_allowed=exam.max_attempts,
                    can_start=exam.is_open(now)
                    and (open_one is not None or len(tries) < exam.max_attempts)
                    and actor.user_id == student_id,
                    in_progress_attempt_id=open_one.id if open_one else None,
                    results_visible=visible,
                    score=done.score if visible and done else None,
                    max_score=done.max_score if visible and done else None,
                    percent=done.percent if visible and done else None,
                )
            )
        return out

    # ---- sitting ---------------------------------------------------------------------------------

    async def start(self, actor: Principal, exam_id: UUID) -> Paper:
        """Starts an attempt, or resumes the one already open."""
        actor.require_realm(Realm.SCHOOL)
        _require_student(actor)
        now = self._clock.now()
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            exam = await uow.cbt.get_exam(exam_id)
            if exam is None or exam.status is not ExamStatus.PUBLISHED:
                raise NotFound("Exam not found.")
            await self._enrolled(uow, exam, actor.user_id)
            await require_feature(uow, exam.grade_level, SectionFeature.CBT)
            items = await uow.cbt.items(exam.id)
            tries = await uow.cbt.attempts_of(exam.id, actor.user_id)
            current = next((a for a in tries if a.status is AttemptStatus.IN_PROGRESS), None)
            if current is not None and not current.expired(now):
                await uow.rollback()
                return self._paper(exam, current, items, now)
            if current is not None:
                current.submit(items, now)
                await uow.cbt.save_attempt(current)
            if not exam.is_open(now):
                code = "exam_not_open" if now < exam.opens_at else "exam_closed"
                raise Conflict("This exam isn't open now.", code=code)
            if len(tries) >= exam.max_attempts:
                raise Conflict("You've used all your attempts.", code="no_attempts_left")
            attempt = Attempt.start(
                exam=exam,
                items=items,
                student_id=actor.user_id,
                attempt_no=len(tries) + 1,
                now=now,
                seed=int.from_bytes(self._secrets.random_bytes(8), "big"),
            )
            await uow.cbt.add_attempt(attempt)
            uow.audit(
                audit.by(
                    actor,
                    "cbt.attempt_started",
                    target_type="cbt_attempt",
                    target_id=attempt.id,
                    exam_id=str(exam.id),
                    attempt_no=attempt.attempt_no,
                )
            )
            await uow.commit()
        return self._paper(exam, attempt, items, now)

    async def paper(self, actor: Principal, attempt_id: UUID) -> Paper:
        actor.require_realm(Realm.SCHOOL)
        now = self._clock.now()
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            attempt, exam, items = await self._own(uow, actor, attempt_id, for_update=True)
            if attempt.status is AttemptStatus.IN_PROGRESS and attempt.expired(now):
                attempt.submit(items, now)
                await uow.cbt.save_attempt(attempt)
                # audit: not needed. The clock ran out; the attempt was audited when it started.
                await uow.commit()
            else:
                await uow.rollback()
        if attempt.status is not AttemptStatus.IN_PROGRESS:
            raise Conflict("This attempt has been submitted.", code="attempt_submitted")
        return self._paper(exam, attempt, items, now)

    async def save(
        self, actor: Principal, attempt_id: UUID, answers: list[tuple[UUID, Any]]
    ) -> SaveResult:
        """Saves answers as the student goes; send only what changed. An empty answer clears."""
        actor.require_realm(Realm.SCHOOL)
        if not 1 <= len(answers) <= MAX_ANSWERS_PER_SAVE:
            raise ValidationFailed(
                f"Send 1 to {MAX_ANSWERS_PER_SAVE} answers at a time.", details={"field": "answers"}
            )
        now = self._clock.now()
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            attempt, _, items = await self._own(uow, actor, attempt_id, for_update=True)
            by_id = {i.id: i for i in items}
            for item_id, response in answers:
                item = by_id.get(item_id)
                if item is None:
                    raise NotFound("That question isn't on this paper.")
                attempt.answer(item, response, now)
            await uow.cbt.save_attempt(attempt)
            # audit: not needed. Answers in progress; the submission is audited.
            await uow.commit()
        return SaveResult(
            saved=len(answers), answered=len(attempt.answers), seconds_left=attempt.time_left(now)
        )

    async def submit(self, actor: Principal, attempt_id: UUID) -> AttemptResult:
        actor.require_realm(Realm.SCHOOL)
        now = self._clock.now()
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            attempt, exam, items = await self._own(uow, actor, attempt_id, for_update=True)
            if attempt.status is AttemptStatus.SUBMITTED:
                await uow.rollback()
                return self._result(exam, attempt, items, now)
            attempt.submit(items, now)
            await uow.cbt.save_attempt(attempt)
            uow.audit(
                audit.by(
                    actor,
                    "cbt.attempt_submitted",
                    target_type="cbt_attempt",
                    target_id=attempt.id,
                    exam_id=str(exam.id),
                    score=str(attempt.score),
                    max_score=str(attempt.max_score),
                    auto=attempt.auto_submitted,
                )
            )
            await uow.commit()
        return self._result(exam, attempt, items, now)

    async def review(self, actor: Principal, attempt_id: UUID) -> AttemptResult:
        """The student, a parent, or the exam's staff. Families see marks once results are
        visible; staff always do."""
        actor.require_realm(Realm.SCHOOL)
        now = self._clock.now()
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            attempt = await uow.cbt.get_attempt(attempt_id)
            if attempt is None:
                raise NotFound("Attempt not found.")
            exam = await uow.cbt.get_exam(attempt.exam_id)
            if exam is None:
                raise NotFound("Attempt not found.")
            staff = False
            if not await is_guardian_or_self(uow, actor, attempt.student_id):
                try:
                    await may_oversee(uow, actor, exam)
                except PermissionDenied as exc:
                    raise NotFound("Attempt not found.") from exc
                staff = True
            items = await uow.cbt.items(exam.id)
        return self._result(exam, attempt, items, now, staff=staff)

    async def finish_overdue(self, *, limit: int = 500) -> int:
        """Submits attempts left open past their deadline. Safe on several workers at once."""
        now = self._clock.now()
        async with self._uow_factory(Scope.platform_wide(), read_only=True) as uow:
            overdue = await uow.cbt.overdue_attempts(now, limit)
        done = 0
        for stale in overdue:
            async with self._uow_factory(Scope.tenant(stale.tenant_id)) as uow:
                attempt = await uow.cbt.get_attempt(stale.id, for_update=True)
                if attempt is None or attempt.status is not AttemptStatus.IN_PROGRESS:
                    continue
                attempt.submit(await uow.cbt.items(attempt.exam_id), now)
                await uow.cbt.save_attempt(attempt)
                # audit: not needed. The clock ran out; the start was audited.
                await uow.commit()
                done += 1
        return done

    # ---- helpers ---------------------------------------------------------------------------------

    @staticmethod
    async def _may_see(uow: UnitOfWork, actor: Principal, student_id: UUID) -> None:
        if actor.user_id == student_id:
            _require_student(actor)
            return
        actor.require(READ)
        if SchoolRole.PARENT.value not in actor.roles or not await uow.guardians.is_guardian(
            actor.user_id, student_id
        ):
            raise PermissionDenied("You can only see your own child's exams.")

    @staticmethod
    async def _enrolled(uow: UnitOfWork, exam: Exam, student_id: UUID) -> None:
        session_id = await session_for(uow, exam)
        class_id = (
            await uow.academics.class_of_student(student_id, session_id) if session_id else None
        )
        if class_id not in exam.class_ids or session_id is None:
            raise NotFound("Exam not found.")
        if not await takes(
            uow, await uow.academics.get_subject(exam.subject_id), student_id, session_id
        ):
            raise NotFound("Exam not found.")

    @staticmethod
    async def _own(
        uow: UnitOfWork, actor: Principal, attempt_id: UUID, *, for_update: bool
    ) -> tuple[Attempt, Exam, list[ExamItem]]:
        attempt = await uow.cbt.get_attempt(attempt_id, for_update=for_update)
        if attempt is None or attempt.student_id != actor.user_id:
            raise NotFound("Attempt not found.")
        exam = await uow.cbt.get_exam(attempt.exam_id)
        if exam is None:
            raise NotFound("Attempt not found.")
        return attempt, exam, await uow.cbt.items(exam.id)

    @staticmethod
    def _paper(exam: Exam, attempt: Attempt, items: list[ExamItem], now: datetime) -> Paper:
        by_id = {i.id: i for i in items}
        questions = []
        for n, item_id in enumerate(attempt.item_order, start=1):
            item = by_id.get(item_id)
            if item is None or item.content is None:
                continue
            texts = {o.id: o.text for o in item.content.options}
            order = attempt.option_orders.get(str(item.id), list(texts))
            questions.append(
                PaperQuestion(
                    item_id=item.id,
                    number=n,
                    kind=item.content.kind.value,
                    prompt=item.content.prompt,
                    options=[{"id": oid, "text": texts[oid]} for oid in order if oid in texts],
                    points=item.points,
                    answer=attempt.answers.get(str(item.id)),
                )
            )
        return Paper(
            attempt_id=attempt.id,
            exam_id=exam.id,
            title=exam.title,
            instructions=exam.instructions,
            attempt_no=attempt.attempt_no,
            started_at=attempt.started_at,
            deadline_at=attempt.deadline_at,
            seconds_left=attempt.time_left(now),
            questions=questions,
        )

    @staticmethod
    def _result(
        exam: Exam,
        attempt: Attempt,
        items: list[ExamItem],
        now: datetime,
        *,
        staff: bool = False,
    ) -> AttemptResult:
        submitted = attempt.status is AttemptStatus.SUBMITTED
        visible = submitted and (staff or exam.results_visible(now, submitted=True))
        questions: list[ReviewQuestion] = []
        if visible:
            by_id = {i.id: i for i in items}
            for n, item_id in enumerate(attempt.item_order, start=1):
                item = by_id.get(item_id)
                if item is None or item.content is None:
                    continue
                questions.append(
                    ReviewQuestion(
                        item_id=item.id,
                        number=n,
                        kind=item.content.kind.value,
                        prompt=item.content.prompt,
                        options=[{"id": o.id, "text": o.text} for o in item.content.options],
                        points=item.points,
                        your_answer=attempt.answers.get(str(item.id)),
                        right_answer=list(item.content.answer),
                        explanation=item.content.explanation,
                        marks=Decimal(attempt.marks.get(str(item.id), "0")),
                    )
                )
        return AttemptResult(
            attempt_id=attempt.id,
            exam_id=exam.id,
            status=attempt.status.value,
            submitted_at=attempt.submitted_at,
            auto_submitted=attempt.auto_submitted,
            results_visible=visible,
            score=attempt.score if visible else None,
            max_score=attempt.max_score if visible else None,
            percent=attempt.percent if visible else None,
            questions=questions,
        )
