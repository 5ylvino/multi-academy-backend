"""Persistence port for external examinations."""

from __future__ import annotations

from datetime import datetime
from typing import Protocol
from uuid import UUID

from app.domain.external_exams.exams import ExamBody, ExamEntry, ExternalExam, SubjectResult


class ExternalExamRepository(Protocol):
    async def bodies(self) -> list[ExamBody]: ...

    async def get_body(self, body_id: UUID) -> ExamBody | None: ...

    async def add_bodies(self, bodies: list[ExamBody]) -> None:
        """Raises ``Conflict`` (``body_code_taken``) for a code already in use."""
        ...

    async def save_body(self, body: ExamBody) -> None: ...

    async def exams(self, *, year: int | None = None) -> list[ExternalExam]: ...

    async def get_exam(self, exam_id: UUID, *, for_update: bool = False) -> ExternalExam | None: ...

    async def add_exam(self, exam: ExternalExam) -> None: ...

    async def save_exam(self, exam: ExternalExam) -> None: ...

    async def entries(self, exam_id: UUID) -> list[ExamEntry]: ...

    async def entries_of(self, student_id: UUID) -> list[ExamEntry]: ...

    async def get_entry(self, entry_id: UUID, *, for_update: bool = False) -> ExamEntry | None: ...

    async def add_entry(self, entry: ExamEntry) -> None:
        """Raises ``Conflict`` (``already_entered`` or ``candidate_number_taken``)."""
        ...

    async def save_entry(self, entry: ExamEntry) -> None:
        """Raises ``Conflict`` (``candidate_number_taken``)."""
        ...

    async def results(self, entry_ids: list[UUID]) -> dict[UUID, list[SubjectResult]]: ...

    async def save_results(
        self, entry_id: UUID, results: list[SubjectResult], *, by: UUID, now: datetime
    ) -> None:
        """Insert or replace each subject's result."""
        ...


__all__ = ["ExternalExamRepository"]
