from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.external_exams.exams import (
    EntryStatus,
    ExamBody,
    ExamEntry,
    ExamStatus,
    ExternalExam,
    Grading,
    SubjectResult,
)
from app.domain.shared.errors import Conflict
from app.infrastructure.persistence.models.external_exams import (
    ExamBodyRow,
    ExamEntryRow,
    ExamResultRow,
    ExternalExamRow,
)
from app.infrastructure.persistence.repositories.scope_state import ScopeState


def _body(r: ExamBodyRow) -> ExamBody:
    return ExamBody(id=r.id, tenant_id=r.tenant_id, code=r.code, name=r.name, active=r.active)


def _exam(r: ExternalExamRow) -> ExternalExam:
    return ExternalExam(
        id=r.id,
        tenant_id=r.tenant_id,
        body_id=r.body_id,
        name=r.name,
        year=r.year,
        grading=Grading(r.grading),
        grade_levels=tuple(r.grade_levels),
        min_subjects=r.min_subjects,
        max_subjects=r.max_subjects,
        required_codes=tuple(r.required_codes),
        credits_needed=r.credits_needed,
        register_by=r.register_by,
        status=ExamStatus(r.status),
        created_at=r.created_at,
    )


def _entry(r: ExamEntryRow) -> ExamEntry:
    return ExamEntry(
        id=r.id,
        tenant_id=r.tenant_id,
        exam_id=r.exam_id,
        student_id=r.student_id,
        subject_ids=tuple(r.subject_ids),
        candidate_number=r.candidate_number,
        status=EntryStatus(r.status),
        created_at=r.created_at,
    )


def _entry_conflict(exc: IntegrityError) -> Conflict | None:
    text = str(exc.orig)
    if "uq_external_exam_entries_candidate" in text:
        return Conflict(
            "Another candidate in this exam has that number.",
            code="candidate_number_taken",
            details={"field": "candidate_number"},
        )
    if "uq_external_exam_entries_student" in text:
        return Conflict("This student is already entered.", code="already_entered")
    return None


class SqlExternalExamRepository:
    def __init__(self, session: AsyncSession, scope: ScopeState) -> None:
        self._s = session
        self._scope = scope

    @property
    def _tid(self) -> UUID:
        if self._scope.tenant_id is None:
            raise RuntimeError("External exams need a tenant scope.")
        return self._scope.tenant_id

    async def bodies(self) -> list[ExamBody]:
        rows = await self._s.scalars(
            select(ExamBodyRow).where(ExamBodyRow.tenant_id == self._tid).order_by(ExamBodyRow.code)
        )
        return [_body(r) for r in rows]

    async def get_body(self, body_id: UUID) -> ExamBody | None:
        row = await self._s.get(ExamBodyRow, (self._tid, body_id))
        return _body(row) if row is not None else None

    async def add_bodies(self, bodies: list[ExamBody]) -> None:
        try:
            async with self._s.begin_nested():
                for b in bodies:
                    self._s.add(
                        ExamBodyRow(
                            tenant_id=b.tenant_id,
                            id=b.id,
                            code=b.code,
                            name=b.name,
                            active=b.active,
                        )
                    )
                await self._s.flush()
        except IntegrityError as exc:
            if "uq_external_exam_bodies_code" in str(exc.orig):
                raise Conflict(
                    "That code is already in use.",
                    code="body_code_taken",
                    details={"field": "code"},
                ) from exc
            raise

    async def save_body(self, body: ExamBody) -> None:
        row = await self._s.get(ExamBodyRow, (self._tid, body.id))
        if row is None:
            raise RuntimeError("Exam body row missing.")
        row.name, row.active = body.name, body.active
        await self._s.flush()

    async def exams(self, *, year: int | None = None) -> list[ExternalExam]:
        stmt = select(ExternalExamRow).where(ExternalExamRow.tenant_id == self._tid)
        if year is not None:
            stmt = stmt.where(ExternalExamRow.year == year)
        rows = await self._s.scalars(
            stmt.order_by(ExternalExamRow.year.desc(), ExternalExamRow.name, ExternalExamRow.id)
        )
        return [_exam(r) for r in rows]

    async def get_exam(self, exam_id: UUID, *, for_update: bool = False) -> ExternalExam | None:
        stmt = select(ExternalExamRow).where(
            ExternalExamRow.tenant_id == self._tid, ExternalExamRow.id == exam_id
        )
        if for_update:
            stmt = stmt.with_for_update()
        row = await self._s.scalar(stmt)
        return _exam(row) if row is not None else None

    @staticmethod
    def _exam_values(e: ExternalExam) -> dict[str, object]:
        return {
            "body_id": e.body_id,
            "name": e.name,
            "year": e.year,
            "grading": e.grading.value,
            "grade_levels": list(e.grade_levels),
            "min_subjects": e.min_subjects,
            "max_subjects": e.max_subjects,
            "required_codes": list(e.required_codes),
            "credits_needed": e.credits_needed,
            "register_by": e.register_by,
            "status": e.status.value,
        }

    async def add_exam(self, exam: ExternalExam) -> None:
        self._s.add(
            ExternalExamRow(
                tenant_id=exam.tenant_id,
                id=exam.id,
                created_at=exam.created_at,
                **self._exam_values(exam),
            )
        )
        await self._s.flush()

    async def save_exam(self, exam: ExternalExam) -> None:
        row = await self._s.get(ExternalExamRow, (self._tid, exam.id))
        if row is None:
            raise RuntimeError("Exam row missing.")
        for key, value in self._exam_values(exam).items():
            setattr(row, key, value)
        await self._s.flush()

    async def entries(self, exam_id: UUID) -> list[ExamEntry]:
        rows = await self._s.scalars(
            select(ExamEntryRow)
            .where(ExamEntryRow.tenant_id == self._tid, ExamEntryRow.exam_id == exam_id)
            .order_by(ExamEntryRow.created_at, ExamEntryRow.id)
        )
        return [_entry(r) for r in rows]

    async def entries_of(self, student_id: UUID) -> list[ExamEntry]:
        rows = await self._s.scalars(
            select(ExamEntryRow)
            .where(ExamEntryRow.tenant_id == self._tid, ExamEntryRow.student_id == student_id)
            .order_by(ExamEntryRow.created_at.desc(), ExamEntryRow.id)
        )
        return [_entry(r) for r in rows]

    async def get_entry(self, entry_id: UUID, *, for_update: bool = False) -> ExamEntry | None:
        stmt = select(ExamEntryRow).where(
            ExamEntryRow.tenant_id == self._tid, ExamEntryRow.id == entry_id
        )
        if for_update:
            stmt = stmt.with_for_update()
        row = await self._s.scalar(stmt)
        return _entry(row) if row is not None else None

    async def add_entry(self, entry: ExamEntry) -> None:
        try:
            async with self._s.begin_nested():
                self._s.add(
                    ExamEntryRow(
                        tenant_id=entry.tenant_id,
                        id=entry.id,
                        exam_id=entry.exam_id,
                        student_id=entry.student_id,
                        subject_ids=list(entry.subject_ids),
                        candidate_number=entry.candidate_number,
                        status=entry.status.value,
                        created_at=entry.created_at,
                    )
                )
                await self._s.flush()
        except IntegrityError as exc:
            conflict = _entry_conflict(exc)
            if conflict is not None:
                raise conflict from exc
            raise

    async def save_entry(self, entry: ExamEntry) -> None:
        row = await self._s.get(ExamEntryRow, (self._tid, entry.id))
        if row is None:
            raise RuntimeError("Entry row missing.")
        try:
            async with self._s.begin_nested():
                row.subject_ids = list(entry.subject_ids)
                row.candidate_number = entry.candidate_number
                row.status = entry.status.value
                await self._s.flush()
        except IntegrityError as exc:
            conflict = _entry_conflict(exc)
            if conflict is not None:
                raise conflict from exc
            raise

    async def results(self, entry_ids: list[UUID]) -> dict[UUID, list[SubjectResult]]:
        if not entry_ids:
            return {}
        rows = await self._s.scalars(
            select(ExamResultRow).where(
                ExamResultRow.tenant_id == self._tid, ExamResultRow.entry_id.in_(entry_ids)
            )
        )
        out: dict[UUID, list[SubjectResult]] = {}
        for r in rows:
            out.setdefault(r.entry_id, []).append(SubjectResult(r.subject_id, r.grade))
        return out

    async def save_results(
        self, entry_id: UUID, results: list[SubjectResult], *, by: UUID, now: datetime
    ) -> None:
        if not results:
            return
        stmt = pg_insert(ExamResultRow).values(
            [
                {
                    "tenant_id": self._tid,
                    "entry_id": entry_id,
                    "subject_id": r.subject_id,
                    "grade": r.grade,
                    "recorded_by": by,
                    "recorded_at": now,
                }
                for r in results
            ]
        )
        await self._s.execute(
            stmt.on_conflict_do_update(
                index_elements=["tenant_id", "entry_id", "subject_id"],
                set_={
                    "grade": stmt.excluded.grade,
                    "recorded_by": stmt.excluded.recorded_by,
                    "recorded_at": stmt.excluded.recorded_at,
                },
            )
        )
