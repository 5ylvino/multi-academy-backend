from __future__ import annotations

from datetime import datetime
from typing import Protocol
from uuid import UUID

from app.domain.cbt.attempts import Attempt
from app.domain.cbt.exams import Exam, ExamItem, ExamStatus
from app.domain.cbt.questions import Difficulty, Question, QuestionStatus
from app.domain.shared.value_objects import Page


class CbtRepository(Protocol):
    # ---- question bank ----
    async def add_question(self, question: Question) -> None: ...

    async def get_question(
        self, question_id: UUID, *, for_update: bool = False
    ) -> Question | None: ...

    async def save_question(self, question: Question) -> None: ...

    async def questions(self, question_ids: set[UUID]) -> dict[UUID, Question]: ...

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
    ) -> Page[Question]: ...

    # ---- exams ----
    async def add_exam(self, exam: Exam) -> None: ...

    async def get_exam(self, exam_id: UUID, *, for_update: bool = False) -> Exam | None: ...

    async def save_exam(self, exam: Exam) -> None: ...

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
        """``class_ids`` keeps exams set for any of those classes; ``levels`` limits sections."""
        ...

    async def items(self, exam_id: UUID) -> list[ExamItem]: ...

    async def replace_items(self, exam_id: UUID, items: list[ExamItem]) -> None: ...

    async def freeze_items(self, exam_id: UUID, items: list[ExamItem]) -> None: ...

    # ---- attempts ----
    async def add_attempt(self, attempt: Attempt) -> None: ...

    async def get_attempt(
        self, attempt_id: UUID, *, for_update: bool = False
    ) -> Attempt | None: ...

    async def save_attempt(self, attempt: Attempt) -> None: ...

    async def attempts_of(self, exam_id: UUID, student_id: UUID) -> list[Attempt]: ...

    async def attempts_for_exam(self, exam_id: UUID) -> list[Attempt]: ...

    async def attempts_by_student(self, student_id: UUID, exam_ids: set[UUID]) -> list[Attempt]: ...

    async def overdue_attempts(self, now: datetime, limit: int) -> list[Attempt]:
        """In-progress attempts past their deadline and grace, oldest first. Across schools when
        the scope is the platform. Each is locked and re-checked when it is submitted."""
        ...
