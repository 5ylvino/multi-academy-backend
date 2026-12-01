"""External examinations (WAEC, NECO, NABTEB, JAMB, BECE).

- ``GET`` / ``POST /external-exams/bodies``, ``PATCH /bodies/{id}``: the exam bodies.
- ``GET`` / ``POST /external-exams``, ``GET`` / ``PATCH /external-exams/{id}``: sittings, with
  entries, results and the headline figure (credits including the required subjects).
- ``POST /external-exams/{id}/entries``, ``PATCH /external-exams/entries/{id}``: candidates.
- ``POST /external-exams/{id}/results``: record or import results by candidate number and
  subject code.
- ``GET /external-exams/students/{id}``: a student's own entries and results.
"""

from __future__ import annotations

from datetime import date
from uuid import UUID

from fastapi import APIRouter, Query, status
from pydantic import Field

from app.domain.external_exams.exams import Grading
from app.presentation.http.dependencies.auth import SchoolPrincipal
from app.presentation.http.dependencies.context import UseCasesDep
from app.presentation.http.v1.schemas import ApiModel
from app.use_cases.external_exams.service import ResultRow

router = APIRouter(prefix="/external-exams", tags=["external exams"])


class BodyModel(ApiModel):
    id: UUID
    code: str
    name: str
    active: bool


class BodyRequest(ApiModel):
    code: str = Field(min_length=1, max_length=16)
    name: str = Field(min_length=1, max_length=120)


class BodyUpdateRequest(ApiModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    active: bool | None = None


class ExamModel(ApiModel):
    id: UUID
    body_id: UUID
    body_code: str
    name: str
    year: int
    grading: Grading
    grade_levels: list[str]
    min_subjects: int
    max_subjects: int
    required_codes: list[str]
    credits_needed: int
    register_by: date | None
    status: str
    candidates: int


class ExamRequest(ApiModel):
    body_id: UUID
    name: str = Field(min_length=1, max_length=120)
    year: int = Field(ge=2000, le=2100)
    grading: Grading
    grade_levels: list[str] = Field(min_length=1, max_length=20)
    min_subjects: int = Field(ge=1, le=12)
    max_subjects: int = Field(ge=1, le=12)
    required_codes: list[str] = Field(default_factory=list, max_length=6)
    credits_needed: int = Field(default=0, ge=0, le=12)
    register_by: date | None = None


class ExamUpdateRequest(ApiModel):
    """Only the fields sent change. ``open_registration`` false closes registration."""

    name: str | None = Field(default=None, min_length=1, max_length=120)
    register_by: date | None = None
    min_subjects: int | None = Field(default=None, ge=1, le=12)
    max_subjects: int | None = Field(default=None, ge=1, le=12)
    required_codes: list[str] | None = Field(default=None, max_length=6)
    credits_needed: int | None = Field(default=None, ge=0, le=12)
    open_registration: bool | None = None


class ResultModel(ApiModel):
    subject_id: UUID
    subject_code: str
    subject_name: str
    grade: str
    credit: bool


class EntryModel(ApiModel):
    id: UUID
    exam_id: UUID
    student_id: UUID
    student_name: str
    candidate_number: str | None
    status: str
    subject_ids: list[UUID]
    results: list[ResultModel]
    meets_target: bool | None
    total: int | None


class SubjectSummaryModel(ApiModel):
    subject_code: str
    subject_name: str
    sat: int
    credits: int


class SummaryModel(ApiModel):
    candidates: int
    with_results: int
    meeting_target: int
    target_rate: str | None
    subjects: list[SubjectSummaryModel]


class ExamDetailModel(ApiModel):
    exam: ExamModel
    entries: list[EntryModel]
    summary: SummaryModel


class EntryRequest(ApiModel):
    student_id: UUID
    subject_ids: list[UUID] = Field(min_length=1, max_length=12)
    candidate_number: str | None = Field(default=None, max_length=24)


class EntryUpdateRequest(ApiModel):
    subject_ids: list[UUID] | None = Field(default=None, min_length=1, max_length=12)
    #: Send ``null`` to clear the number; leave it out to keep it.
    candidate_number: str | None = Field(default="", max_length=24)
    withdraw: bool = False


class ResultRowModel(ApiModel):
    candidate_number: str = Field(min_length=1, max_length=24)
    subject_code: str = Field(min_length=1, max_length=32)
    grade: str = Field(min_length=1, max_length=4)


class ResultsRequest(ApiModel):
    rows: list[ResultRowModel] = Field(min_length=1, max_length=5000)


class ResultsRecordedModel(ApiModel):
    recorded: int


class StudentExamModel(ApiModel):
    exam: ExamModel
    entry: EntryModel


@router.get("/bodies", response_model=list[BodyModel])
async def bodies(principal: SchoolPrincipal, uc: UseCasesDep) -> list[BodyModel]:
    return [BodyModel.model_validate(b) for b in await uc.external_exams.bodies(principal)]


@router.post("/bodies", response_model=BodyModel, status_code=status.HTTP_201_CREATED)
async def add_body(body: BodyRequest, principal: SchoolPrincipal, uc: UseCasesDep) -> BodyModel:
    view = await uc.external_exams.add_body(principal, code=body.code, name=body.name)
    return BodyModel.model_validate(view)


@router.patch("/bodies/{body_id}", response_model=BodyModel)
async def update_body(
    body_id: UUID, body: BodyUpdateRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> BodyModel:
    view = await uc.external_exams.update_body(
        principal, body_id, name=body.name, active=body.active
    )
    return BodyModel.model_validate(view)


@router.get("/students/{student_id}", response_model=list[StudentExamModel])
async def student_exams(
    student_id: UUID, principal: SchoolPrincipal, uc: UseCasesDep
) -> list[StudentExamModel]:
    views = await uc.external_exams.of_student(principal, student_id)
    return [StudentExamModel.model_validate(v) for v in views]


@router.patch("/entries/{entry_id}", response_model=EntryModel)
async def update_entry(
    entry_id: UUID, body: EntryUpdateRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> EntryModel:
    sent = body.model_fields_set
    clear = "candidate_number" in sent and body.candidate_number is None
    number = body.candidate_number if "candidate_number" in sent and body.candidate_number else None
    view = await uc.external_exams.update_entry(
        principal,
        entry_id,
        subject_ids=body.subject_ids,
        candidate_no=number,
        clear_candidate_number=clear,
        withdraw=body.withdraw,
    )
    return EntryModel.model_validate(view)


@router.get("", response_model=list[ExamModel])
async def exams(
    principal: SchoolPrincipal,
    uc: UseCasesDep,
    year: int | None = Query(default=None, ge=2000, le=2100),
) -> list[ExamModel]:
    return [
        ExamModel.model_validate(e) for e in await uc.external_exams.exams(principal, year=year)
    ]


@router.post("", response_model=ExamModel, status_code=status.HTTP_201_CREATED)
async def create_exam(body: ExamRequest, principal: SchoolPrincipal, uc: UseCasesDep) -> ExamModel:
    view = await uc.external_exams.create_exam(
        principal,
        body_id=body.body_id,
        name=body.name,
        year=body.year,
        grading=body.grading,
        grade_levels=body.grade_levels,
        min_subjects=body.min_subjects,
        max_subjects=body.max_subjects,
        required_codes=body.required_codes,
        credits_needed=body.credits_needed,
        register_by=body.register_by,
    )
    return ExamModel.model_validate(view)


@router.get("/{exam_id}", response_model=ExamDetailModel)
async def exam_detail(
    exam_id: UUID, principal: SchoolPrincipal, uc: UseCasesDep
) -> ExamDetailModel:
    return ExamDetailModel.model_validate(await uc.external_exams.detail(principal, exam_id))


@router.patch("/{exam_id}", response_model=ExamModel)
async def update_exam(
    exam_id: UUID, body: ExamUpdateRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> ExamModel:
    view = await uc.external_exams.update_exam(
        principal,
        exam_id,
        name=body.name,
        register_by=body.register_by,
        min_subjects=body.min_subjects,
        max_subjects=body.max_subjects,
        required_codes=body.required_codes,
        credits_needed=body.credits_needed,
        open_registration=body.open_registration,
    )
    return ExamModel.model_validate(view)


@router.post("/{exam_id}/entries", response_model=EntryModel, status_code=status.HTTP_201_CREATED)
async def enter(
    exam_id: UUID, body: EntryRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> EntryModel:
    view = await uc.external_exams.enter(
        principal,
        exam_id,
        student_id=body.student_id,
        subject_ids=body.subject_ids,
        candidate_no=body.candidate_number,
    )
    return EntryModel.model_validate(view)


@router.post("/{exam_id}/results", response_model=ResultsRecordedModel)
async def record_results(
    exam_id: UUID, body: ResultsRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> ResultsRecordedModel:
    rows = [ResultRow(r.candidate_number, r.subject_code, r.grade) for r in body.rows]
    count = await uc.external_exams.import_results(principal, exam_id, rows)
    return ResultsRecordedModel(recorded=count)
