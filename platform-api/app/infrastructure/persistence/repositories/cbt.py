from __future__ import annotations

import base64
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.cbt.attempts import GRACE, Attempt, AttemptStatus
from app.domain.cbt.exams import Exam, ExamItem, ExamKind, ExamStatus, ResultsPolicy
from app.domain.cbt.questions import Content, Difficulty, Question, QuestionStatus
from app.domain.shared.errors import Conflict, ValidationFailed
from app.domain.shared.value_objects import Page
from app.infrastructure.persistence.models.cbt import (
    CbtAttemptRow,
    CbtExamItemRow,
    CbtExamRow,
    CbtQuestionRow,
)
from app.infrastructure.persistence.repositories.scope_state import ScopeState


def _encode(value: UUID) -> str:
    return base64.urlsafe_b64encode(value.bytes).decode().rstrip("=")


def _decode(cursor: str) -> UUID:
    try:
        return UUID(bytes=base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
    except (ValueError, TypeError) as exc:
        raise ValidationFailed("Cursor is not valid.", details={"field": "cursor"}) from exc


def _question(r: CbtQuestionRow) -> Question:
    return Question(
        id=r.id,
        tenant_id=r.tenant_id,
        subject_id=r.subject_id,
        school_level=r.school_level,
        topic=r.topic,
        content=Content.from_json(
            {
                "kind": r.kind,
                "prompt": r.prompt,
                "options": r.options,
                "answer": r.answer,
                "explanation": r.explanation,
            }
        ),
        points=Decimal(r.points),
        difficulty=Difficulty(r.difficulty),
        status=QuestionStatus(r.status),
        created_by=r.created_by,
        created_at=r.created_at,
        updated_at=r.updated_at,
        version=r.version,
    )


def _question_values(q: Question) -> dict[str, object]:
    c = q.content.to_json()
    return {
        "subject_id": q.subject_id,
        "school_level": q.school_level,
        "topic": q.topic,
        "kind": c["kind"],
        "prompt": c["prompt"],
        "options": c["options"],
        "answer": c["answer"],
        "explanation": c["explanation"],
        "points": q.points,
        "difficulty": q.difficulty.value,
        "status": q.status.value,
        "updated_at": q.updated_at,
        "version": q.version,
    }


def _exam(r: CbtExamRow) -> Exam:
    return Exam(
        id=r.id,
        tenant_id=r.tenant_id,
        title=r.title,
        instructions=r.instructions,
        subject_id=r.subject_id,
        school_level=r.school_level,
        class_ids=frozenset(r.class_ids),
        term_id=r.term_id,
        kind=ExamKind(r.kind),
        duration_minutes=r.duration_minutes,
        opens_at=r.opens_at,
        closes_at=r.closes_at,
        max_attempts=r.max_attempts,
        shuffle_questions=r.shuffle_questions,
        shuffle_options=r.shuffle_options,
        results_policy=ResultsPolicy(r.results_policy),
        status=ExamStatus(r.status),
        created_by=r.created_by,
        created_at=r.created_at,
        published_by=r.published_by,
        published_at=r.published_at,
        results_released_at=r.results_released_at,
        version=r.version,
    )


def _exam_values(e: Exam) -> dict[str, object]:
    return {
        "title": e.title,
        "instructions": e.instructions,
        "class_ids": sorted(e.class_ids),
        "duration_minutes": e.duration_minutes,
        "opens_at": e.opens_at,
        "closes_at": e.closes_at,
        "max_attempts": e.max_attempts,
        "shuffle_questions": e.shuffle_questions,
        "shuffle_options": e.shuffle_options,
        "results_policy": e.results_policy.value,
        "status": e.status.value,
        "published_by": e.published_by,
        "published_at": e.published_at,
        "results_released_at": e.results_released_at,
        "version": e.version,
    }


def _item(r: CbtExamItemRow) -> ExamItem:
    return ExamItem(
        id=r.id,
        position=r.position,
        question_id=r.question_id,
        points=Decimal(r.points),
        content=Content.from_json(r.content) if r.content else None,
    )


def _attempt(r: CbtAttemptRow) -> Attempt:
    return Attempt(
        id=r.id,
        tenant_id=r.tenant_id,
        exam_id=r.exam_id,
        student_id=r.student_id,
        attempt_no=r.attempt_no,
        status=AttemptStatus(r.status),
        started_at=r.started_at,
        deadline_at=r.deadline_at,
        item_order=tuple(r.item_order),
        option_orders={k: list(v) for k, v in (r.option_orders or {}).items()},
        answers=dict(r.answers or {}),
        marks=dict(r.marks or {}),
        score=Decimal(r.score) if r.score is not None else None,
        max_score=Decimal(r.max_score) if r.max_score is not None else None,
        submitted_at=r.submitted_at,
        auto_submitted=r.auto_submitted,
        version=r.version,
    )


class SqlCbtRepository:
    def __init__(self, session: AsyncSession, scope: ScopeState) -> None:
        self._s = session
        self._scope = scope

    @property
    def _tid(self) -> UUID:
        if self._scope.tenant_id is None:
            raise RuntimeError("Computer-based tests need a tenant scope.")
        return self._scope.tenant_id

    # ---- question bank -------------------------------------------------------------------------

    async def add_question(self, question: Question) -> None:
        self._s.add(
            CbtQuestionRow(
                tenant_id=self._tid,
                id=question.id,
                created_by=question.created_by,
                created_at=question.created_at,
                **_question_values(question),
            )
        )
        await self._s.flush()

    async def get_question(self, question_id: UUID, *, for_update: bool = False) -> Question | None:
        stmt = select(CbtQuestionRow).where(
            CbtQuestionRow.tenant_id == self._tid, CbtQuestionRow.id == question_id
        )
        if for_update:
            stmt = stmt.with_for_update()
        row = await self._s.scalar(stmt)
        return _question(row) if row else None

    async def save_question(self, question: Question) -> None:
        await self._s.execute(
            update(CbtQuestionRow)
            .where(CbtQuestionRow.tenant_id == self._tid, CbtQuestionRow.id == question.id)
            .values(**_question_values(question))
        )

    async def questions(self, question_ids: set[UUID]) -> dict[UUID, Question]:
        if not question_ids:
            return {}
        rows = await self._s.scalars(
            select(CbtQuestionRow).where(
                CbtQuestionRow.tenant_id == self._tid, CbtQuestionRow.id.in_(sorted(question_ids))
            )
        )
        return {r.id: _question(r) for r in rows}

    async def list_questions(
        self,
        *,
        subject_id: UUID | None,
        levels: frozenset[str] | None,
        topic: str | None,
        difficulty: Difficulty | None,
        status: QuestionStatus | None,
        search: str | None,
        cursor: str | None,
        limit: int,
    ) -> Page[Question]:
        q = CbtQuestionRow
        stmt = select(q).where(q.tenant_id == self._tid)
        if subject_id is not None:
            stmt = stmt.where(q.subject_id == subject_id)
        if levels is not None:
            stmt = stmt.where(q.school_level.in_(sorted(levels)))
        if topic:
            stmt = stmt.where(func.lower(q.topic) == topic.strip().lower())
        if difficulty is not None:
            stmt = stmt.where(q.difficulty == difficulty.value)
        if status is not None:
            stmt = stmt.where(q.status == status.value)
        if search:
            # Escape LIKE wildcards so a search for "50%" means the text, not a pattern.
            needle = search.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            stmt = stmt.where(q.prompt.ilike(f"%{needle}%", escape="\\"))
        if cursor:
            stmt = stmt.where(q.id < _decode(cursor))
        rows = list(await self._s.scalars(stmt.order_by(q.id.desc()).limit(limit + 1)))
        more = len(rows) > limit
        rows = rows[:limit]
        return Page(
            items=[_question(r) for r in rows],
            next_cursor=_encode(rows[-1].id) if more and rows else None,
        )

    # ---- exams ---------------------------------------------------------------------------------

    async def add_exam(self, exam: Exam) -> None:
        self._s.add(
            CbtExamRow(
                tenant_id=self._tid,
                id=exam.id,
                subject_id=exam.subject_id,
                school_level=exam.school_level,
                term_id=exam.term_id,
                kind=exam.kind.value,
                created_by=exam.created_by,
                created_at=exam.created_at,
                **_exam_values(exam),
            )
        )
        await self._s.flush()

    async def get_exam(self, exam_id: UUID, *, for_update: bool = False) -> Exam | None:
        stmt = select(CbtExamRow).where(CbtExamRow.tenant_id == self._tid, CbtExamRow.id == exam_id)
        if for_update:
            stmt = stmt.with_for_update()
        row = await self._s.scalar(stmt)
        return _exam(row) if row else None

    async def save_exam(self, exam: Exam) -> None:
        await self._s.execute(
            update(CbtExamRow)
            .where(CbtExamRow.tenant_id == self._tid, CbtExamRow.id == exam.id)
            .values(**_exam_values(exam))
        )

    async def list_exams(
        self,
        *,
        class_ids: set[UUID] | None,
        subject_id: UUID | None,
        status: ExamStatus | None,
        levels: frozenset[str] | None,
        cursor: str | None,
        limit: int,
    ) -> Page[Exam]:
        e = CbtExamRow
        stmt = select(e).where(e.tenant_id == self._tid)
        if class_ids is not None:
            if not class_ids:
                return Page(items=[], next_cursor=None)
            stmt = stmt.where(e.class_ids.overlap(sorted(class_ids)))
        if levels is not None:
            stmt = stmt.where(e.school_level.in_(sorted(levels)))
        if subject_id is not None:
            stmt = stmt.where(e.subject_id == subject_id)
        if status is not None:
            stmt = stmt.where(e.status == status.value)
        if cursor:
            stmt = stmt.where(e.id < _decode(cursor))
        rows = list(await self._s.scalars(stmt.order_by(e.id.desc()).limit(limit + 1)))
        more = len(rows) > limit
        rows = rows[:limit]
        return Page(
            items=[_exam(r) for r in rows],
            next_cursor=_encode(rows[-1].id) if more and rows else None,
        )

    async def items(self, exam_id: UUID) -> list[ExamItem]:
        rows = await self._s.scalars(
            select(CbtExamItemRow)
            .where(CbtExamItemRow.tenant_id == self._tid, CbtExamItemRow.exam_id == exam_id)
            .order_by(CbtExamItemRow.position)
        )
        return [_item(r) for r in rows]

    async def replace_items(self, exam_id: UUID, items: list[ExamItem]) -> None:
        await self._s.execute(
            delete(CbtExamItemRow).where(
                CbtExamItemRow.tenant_id == self._tid, CbtExamItemRow.exam_id == exam_id
            )
        )
        self._s.add_all(
            CbtExamItemRow(
                tenant_id=self._tid,
                id=i.id,
                exam_id=exam_id,
                position=i.position,
                question_id=i.question_id,
                points=i.points,
                content=None,
            )
            for i in items
        )
        await self._s.flush()

    async def freeze_items(self, exam_id: UUID, items: list[ExamItem]) -> None:
        for i in items:
            if i.content is None:
                raise RuntimeError("Freeze needs each item's content.")
            await self._s.execute(
                update(CbtExamItemRow)
                .where(
                    CbtExamItemRow.tenant_id == self._tid,
                    CbtExamItemRow.exam_id == exam_id,
                    CbtExamItemRow.id == i.id,
                )
                .values(content=i.content.to_json())
            )

    # ---- attempts ------------------------------------------------------------------------------

    async def add_attempt(self, attempt: Attempt) -> None:
        a = attempt
        self._s.add(
            CbtAttemptRow(
                tenant_id=self._tid,
                id=a.id,
                exam_id=a.exam_id,
                student_id=a.student_id,
                attempt_no=a.attempt_no,
                status=a.status.value,
                started_at=a.started_at,
                deadline_at=a.deadline_at,
                item_order=list(a.item_order),
                option_orders=a.option_orders,
                answers=a.answers,
                marks=a.marks,
                version=a.version,
            )
        )
        try:
            await self._s.flush()
        except IntegrityError as exc:
            # Two starts at once: the unique indexes allow one open attempt and one per number.
            raise Conflict(
                "This exam is already open in another tab. Reload to continue.",
                code="attempt_exists",
            ) from exc

    async def get_attempt(self, attempt_id: UUID, *, for_update: bool = False) -> Attempt | None:
        stmt = select(CbtAttemptRow).where(
            CbtAttemptRow.tenant_id == self._tid, CbtAttemptRow.id == attempt_id
        )
        if for_update:
            stmt = stmt.with_for_update()
        row = await self._s.scalar(stmt)
        return _attempt(row) if row else None

    async def save_attempt(self, attempt: Attempt) -> None:
        a = attempt
        await self._s.execute(
            update(CbtAttemptRow)
            .where(CbtAttemptRow.tenant_id == a.tenant_id, CbtAttemptRow.id == a.id)
            .values(
                status=a.status.value,
                answers=a.answers,
                marks=a.marks,
                score=a.score,
                max_score=a.max_score,
                submitted_at=a.submitted_at,
                auto_submitted=a.auto_submitted,
                version=a.version,
            )
        )

    async def attempts_of(self, exam_id: UUID, student_id: UUID) -> list[Attempt]:
        rows = await self._s.scalars(
            select(CbtAttemptRow)
            .where(
                CbtAttemptRow.tenant_id == self._tid,
                CbtAttemptRow.exam_id == exam_id,
                CbtAttemptRow.student_id == student_id,
            )
            .order_by(CbtAttemptRow.attempt_no)
        )
        return [_attempt(r) for r in rows]

    async def attempts_for_exam(self, exam_id: UUID) -> list[Attempt]:
        rows = await self._s.scalars(
            select(CbtAttemptRow)
            .where(CbtAttemptRow.tenant_id == self._tid, CbtAttemptRow.exam_id == exam_id)
            .order_by(CbtAttemptRow.student_id, CbtAttemptRow.attempt_no)
        )
        return [_attempt(r) for r in rows]

    async def attempts_by_student(self, student_id: UUID, exam_ids: set[UUID]) -> list[Attempt]:
        if not exam_ids:
            return []
        rows = await self._s.scalars(
            select(CbtAttemptRow)
            .where(
                CbtAttemptRow.tenant_id == self._tid,
                CbtAttemptRow.student_id == student_id,
                CbtAttemptRow.exam_id.in_(sorted(exam_ids)),
            )
            .order_by(CbtAttemptRow.attempt_no)
        )
        return [_attempt(r) for r in rows]

    async def overdue_attempts(self, now: datetime, limit: int) -> list[Attempt]:
        a = CbtAttemptRow
        stmt = select(a).where(
            a.status == AttemptStatus.IN_PROGRESS.value, a.deadline_at < now - GRACE
        )
        if self._scope.tenant_id is not None:
            stmt = stmt.where(a.tenant_id == self._scope.tenant_id)
        rows = await self._s.scalars(stmt.order_by(a.deadline_at).limit(limit))
        return [_attempt(r) for r in rows]
