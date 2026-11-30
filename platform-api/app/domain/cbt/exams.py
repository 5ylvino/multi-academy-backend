"""Exams: a paper of questions for one subject and one or more classes, open for a window.

A teacher drafts the paper. Practice quizzes can be opened by their author; tests and exams are
opened by a school leader (``cbt:publish``). Opening freezes every question as it stood, so later
edits to the bank never change a paper students have sat.

Results policy:

- ``after_submit``: each student sees their score and the answers as soon as they submit.
- ``after_close``: everyone sees them once the window has closed.
- ``on_release``: only when a teacher releases them.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from uuid import UUID

from app.domain.cbt.questions import Content, check_points
from app.domain.shared.entity import Entity
from app.domain.shared.errors import Conflict, InvalidStateTransition, ValidationFailed
from app.domain.shared.ids import new_id

MAX_ITEMS = 200
MAX_DURATION_MINUTES = 6 * 60
MAX_ATTEMPTS = 10
MAX_WINDOW = timedelta(days=60)


class ExamKind(StrEnum):
    PRACTICE = "practice"
    TEST = "test"
    EXAM = "exam"


class ResultsPolicy(StrEnum):
    AFTER_SUBMIT = "after_submit"
    AFTER_CLOSE = "after_close"
    ON_RELEASE = "on_release"


class ExamStatus(StrEnum):
    DRAFT = "draft"
    PUBLISHED = "published"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True)
class ExamItem:
    id: UUID
    position: int
    question_id: UUID
    points: Decimal
    #: Filled in when the exam is opened; the live bank question until then.
    content: Content | None = None


@dataclass(kw_only=True, eq=False)
class Exam(Entity):
    tenant_id: UUID
    title: str
    instructions: str | None
    subject_id: UUID
    school_level: str
    class_ids: frozenset[UUID]
    term_id: UUID | None
    kind: ExamKind
    duration_minutes: int
    opens_at: datetime
    closes_at: datetime
    max_attempts: int
    shuffle_questions: bool
    shuffle_options: bool
    results_policy: ResultsPolicy
    status: ExamStatus
    created_by: UUID
    created_at: datetime
    published_by: UUID | None = None
    published_at: datetime | None = None
    results_released_at: datetime | None = None
    version: int = 1

    @classmethod
    def draft(
        cls,
        *,
        tenant_id: UUID,
        title: str,
        instructions: str | None,
        subject_id: UUID,
        school_level: str,
        class_ids: frozenset[UUID],
        term_id: UUID | None,
        kind: ExamKind,
        duration_minutes: int,
        opens_at: datetime,
        closes_at: datetime,
        max_attempts: int,
        shuffle_questions: bool,
        shuffle_options: bool,
        results_policy: ResultsPolicy,
        by: UUID,
        now: datetime,
    ) -> Exam:
        exam = cls(
            id=new_id(),
            tenant_id=tenant_id,
            title="",
            instructions=None,
            subject_id=subject_id,
            school_level=school_level,
            class_ids=frozenset(),
            term_id=term_id,
            kind=kind,
            duration_minutes=0,
            opens_at=opens_at,
            closes_at=closes_at,
            max_attempts=1,
            shuffle_questions=shuffle_questions,
            shuffle_options=shuffle_options,
            results_policy=results_policy,
            status=ExamStatus.DRAFT,
            created_by=by,
            created_at=now,
        )
        exam._settle(
            title=title,
            instructions=instructions,
            class_ids=class_ids,
            duration_minutes=duration_minutes,
            opens_at=opens_at,
            closes_at=closes_at,
            max_attempts=max_attempts,
        )
        return exam

    def _settle(
        self,
        *,
        title: str,
        instructions: str | None,
        class_ids: frozenset[UUID],
        duration_minutes: int,
        opens_at: datetime,
        closes_at: datetime,
        max_attempts: int,
    ) -> None:
        clean = " ".join(title.split())
        if not 3 <= len(clean) <= 160:
            raise ValidationFailed(
                "Give a title of 3 to 160 characters.", details={"field": "title"}
            )
        if instructions and len(instructions) > 4000:
            raise ValidationFailed(
                "Keep instructions to 4000 characters.", details={"field": "instructions"}
            )
        if not class_ids:
            raise ValidationFailed("Pick at least one class.", details={"field": "class_ids"})
        if not 1 <= duration_minutes <= MAX_DURATION_MINUTES:
            raise ValidationFailed(
                "Give a duration of 1 minute to 6 hours.", details={"field": "duration_minutes"}
            )
        if closes_at <= opens_at:
            raise ValidationFailed(
                "The exam must close after it opens.", details={"field": "closes_at"}
            )
        if closes_at - opens_at > MAX_WINDOW:
            raise ValidationFailed("Keep the window to 60 days.", details={"field": "closes_at"})
        if not 1 <= max_attempts <= MAX_ATTEMPTS:
            raise ValidationFailed("Allow 1 to 10 attempts.", details={"field": "max_attempts"})
        if self.kind is not ExamKind.PRACTICE and max_attempts != 1:
            raise ValidationFailed(
                "Tests and exams allow one attempt.", details={"field": "max_attempts"}
            )
        self.title = clean
        self.instructions = instructions.strip() or None if instructions else None
        self.class_ids = class_ids
        self.duration_minutes = duration_minutes
        self.opens_at, self.closes_at = opens_at, closes_at
        self.max_attempts = max_attempts

    def _editable(self) -> None:
        if self.status is not ExamStatus.DRAFT:
            raise Conflict("Only a draft can be changed.", code="exam_not_draft")

    def revise(
        self,
        *,
        title: str,
        instructions: str | None,
        class_ids: frozenset[UUID],
        duration_minutes: int,
        opens_at: datetime,
        closes_at: datetime,
        max_attempts: int,
        shuffle_questions: bool,
        shuffle_options: bool,
        results_policy: ResultsPolicy,
    ) -> None:
        self._editable()
        self.shuffle_questions, self.shuffle_options = shuffle_questions, shuffle_options
        self.results_policy = results_policy
        self._settle(
            title=title,
            instructions=instructions,
            class_ids=class_ids,
            duration_minutes=duration_minutes,
            opens_at=opens_at,
            closes_at=closes_at,
            max_attempts=max_attempts,
        )
        self.version += 1

    def check_items(self, items: list[ExamItem]) -> None:
        self._editable()
        if len(items) > MAX_ITEMS:
            raise ValidationFailed(
                f"Use at most {MAX_ITEMS} questions.", details={"field": "items"}
            )
        if len({i.question_id for i in items}) != len(items):
            raise ValidationFailed("A question is on the paper twice.", details={"field": "items"})
        for item in items:
            check_points(item.points)

    def publish(self, *, by: UUID, now: datetime, items: list[ExamItem]) -> None:
        self._editable()
        if not items:
            raise ValidationFailed("Add at least one question.", code="exam_empty")
        if any(i.content is None for i in items):
            raise ValidationFailed("Every question must be frozen to publish.")
        if self.closes_at <= now:
            raise ValidationFailed("The window has already closed.", details={"field": "closes_at"})
        self.status = ExamStatus.PUBLISHED
        self.published_by, self.published_at = by, now
        self.version += 1

    def cancel(self, now: datetime) -> None:
        if self.status is ExamStatus.CANCELLED:
            raise InvalidStateTransition("This exam is already cancelled.")
        if self.status is ExamStatus.PUBLISHED and self.opens_at <= now:
            raise Conflict(
                "Students may already have sat it. Close it early instead.", code="exam_started"
            )
        self.status = ExamStatus.CANCELLED
        self.version += 1

    def close_now(self, now: datetime) -> None:
        if self.status is not ExamStatus.PUBLISHED:
            raise Conflict("Only an open exam can be closed.", code="exam_not_published")
        if self.closes_at <= now:
            raise Conflict("It has already closed.", code="exam_closed")
        self.closes_at = max(now, self.opens_at)
        self.version += 1

    def release_results(self, now: datetime) -> None:
        if self.status is not ExamStatus.PUBLISHED:
            raise Conflict("Only a published exam has results.", code="exam_not_published")
        if self.results_released_at is not None:
            raise Conflict("Results are already out.", code="already_released")
        self.results_released_at = now
        self.version += 1

    def is_open(self, now: datetime) -> bool:
        return self.status is ExamStatus.PUBLISHED and self.opens_at <= now < self.closes_at

    def results_visible(self, now: datetime, *, submitted: bool) -> bool:
        if self.status is not ExamStatus.PUBLISHED:
            return False
        if self.results_released_at is not None:
            return True
        if self.results_policy is ResultsPolicy.AFTER_SUBMIT:
            return submitted
        if self.results_policy is ResultsPolicy.AFTER_CLOSE:
            return now >= self.closes_at
        return False
