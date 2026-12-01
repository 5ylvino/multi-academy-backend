"""Results settings, conduct and skills ratings, and each student's academic record."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, status
from pydantic import Field

from app.presentation.http.dependencies.auth import SchoolPrincipal
from app.presentation.http.dependencies.context import UseCasesDep
from app.presentation.http.v1.schemas import ApiModel
from app.use_cases.assessment.conduct import HistoricalInput, RatingEntry

router = APIRouter(prefix="/assessment", tags=["assessment"])

Percent = Annotated[Decimal, Field(ge=0, le=100, max_digits=5, decimal_places=2)]


class PolicyResponse(ApiModel):
    cumulative: bool = Field(
        description="Later terms grade on the average of this and earlier terms' totals."
    )
    class_positions: bool = Field(description="Report cards print the position in class.")
    subject_positions: bool = Field(description="Report cards print each subject's position.")
    pass_mark: Decimal = Field(description="Session average suggested for promotion.")


class PolicyRequest(ApiModel):
    cumulative: bool | None = None
    class_positions: bool | None = None
    subject_positions: bool | None = None
    pass_mark: Percent | None = None


class TraitModel(ApiModel):
    code: str = Field(min_length=1, max_length=32, examples=["punctuality"])
    name: str = Field(min_length=1, max_length=60, examples=["Punctuality"])
    domain: Literal["affective", "psychomotor"]


class TraitsRequest(ApiModel):
    traits: list[TraitModel] = Field(min_length=1, max_length=30)


class StudentRatingsModel(ApiModel):
    student_id: UUID
    student_name: str
    ratings: dict[str, int] = Field(description="Rating 1-5 by trait code.")


class ClassRatingsResponse(ApiModel):
    term_id: UUID
    class_id: UUID
    class_name: str
    traits: list[TraitModel]
    scale: dict[int, str]
    students: list[StudentRatingsModel]
    can_edit: bool


class RatingEntryModel(ApiModel):
    student_id: UUID
    trait: str = Field(min_length=1, max_length=32)
    rating: int | None = Field(ge=1, le=5, description="null clears the rating.")


class RatingsRequest(ApiModel):
    term_id: UUID
    class_id: UUID
    entries: list[RatingEntryModel] = Field(min_length=1, max_length=3_000)


class HistoricalLineModel(ApiModel):
    subject: str = Field(min_length=1, max_length=120)
    score: Percent | None = None
    grade: str | None = Field(default=None, max_length=4)


class HistoricalRequest(ApiModel):
    school_name: str = Field(min_length=1, max_length=160)
    session_label: str = Field(min_length=1, max_length=40, examples=["2024/2025"])
    term_label: str = Field(default="", max_length=40, examples=["Third Term"])
    level_label: str = Field(min_length=1, max_length=60, examples=["JSS 2"])
    subjects: list[HistoricalLineModel] = Field(default_factory=list, max_length=30)
    average: Percent | None = None
    note: str = Field(default="", max_length=500)


class HistoricalLineResponse(HistoricalLineModel):
    #: The subject here, on lines brought over from the previous system.
    subject_id: UUID | None = None


class HistoricalResponse(ApiModel):
    id: UUID
    school_name: str
    session_label: str
    term_label: str
    level_label: str
    subjects: list[HistoricalLineResponse]
    average: Decimal | None
    note: str
    recorded_at: datetime
    voided: bool
    void_reason: str | None
    term_id: UUID | None = Field(
        default=None,
        description="Set on terms brought over from the school's previous system; these count "
        "towards the session's cumulative results.",
    )


class VoidRequest(ApiModel):
    reason: str = Field(min_length=1, max_length=500)


class RecordTermModel(ApiModel):
    term_id: UUID
    term_name: str
    session_name: str
    class_name: str
    grade_level: str
    average: str | None
    grade: str | None
    position: int | None
    out_of: int
    released_at: datetime


class AcademicRecordResponse(ApiModel):
    student_id: UUID
    student_name: str
    terms: list[RecordTermModel] = Field(description="Report cards released here, newest first.")
    historical: list[HistoricalResponse] = Field(
        description="Results from a previous school or an earlier system, as entered."
    )


@router.get("/settings", response_model=PolicyResponse)
async def get_policy(principal: SchoolPrincipal, uc: UseCasesDep) -> PolicyResponse:
    return PolicyResponse.model_validate(await uc.conduct.policy(principal))


@router.patch("/settings", response_model=PolicyResponse)
async def set_policy(
    body: PolicyRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> PolicyResponse:
    view = await uc.conduct.set_policy(
        principal,
        cumulative=body.cumulative,
        class_positions=body.class_positions,
        subject_positions=body.subject_positions,
        pass_mark=body.pass_mark,
    )
    return PolicyResponse.model_validate(view)


@router.get("/traits", response_model=list[TraitModel])
async def get_traits(principal: SchoolPrincipal, uc: UseCasesDep) -> list[TraitModel]:
    return [TraitModel.model_validate(t) for t in await uc.conduct.traits(principal)]


@router.put("/traits", response_model=list[TraitModel])
async def set_traits(
    body: TraitsRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> list[TraitModel]:
    views = await uc.conduct.set_traits(
        principal, [(t.code, t.name, t.domain) for t in body.traits]
    )
    return [TraitModel.model_validate(t) for t in views]


@router.get("/terms/{term_id}/classes/{class_id}/ratings", response_model=ClassRatingsResponse)
async def class_ratings(
    term_id: UUID, class_id: UUID, principal: SchoolPrincipal, uc: UseCasesDep
) -> ClassRatingsResponse:
    view = await uc.conduct.class_ratings(principal, term_id=term_id, class_id=class_id)
    return ClassRatingsResponse.model_validate(view)


@router.put("/ratings", response_model=ClassRatingsResponse)
async def save_ratings(
    body: RatingsRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> ClassRatingsResponse:
    view = await uc.conduct.rate(
        principal,
        term_id=body.term_id,
        class_id=body.class_id,
        entries=[RatingEntry(e.student_id, e.trait, e.rating) for e in body.entries],
    )
    return ClassRatingsResponse.model_validate(view)


@router.get("/students/{student_id}/record", response_model=AcademicRecordResponse)
async def academic_record(
    student_id: UUID, principal: SchoolPrincipal, uc: UseCasesDep
) -> AcademicRecordResponse:
    return AcademicRecordResponse.model_validate(await uc.conduct.record(principal, student_id))


@router.post(
    "/students/{student_id}/historical-results",
    response_model=HistoricalResponse,
    status_code=status.HTTP_201_CREATED,
)
async def add_historical(
    student_id: UUID, body: HistoricalRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> HistoricalResponse:
    view = await uc.conduct.add_historical(
        principal,
        student_id,
        HistoricalInput(
            school_name=body.school_name,
            session_label=body.session_label,
            term_label=body.term_label,
            level_label=body.level_label,
            subjects=[(s.subject, s.score, s.grade) for s in body.subjects],
            average=body.average,
            note=body.note,
        ),
    )
    return HistoricalResponse.model_validate(view)


@router.post(
    "/students/{student_id}/historical-results/{record_id}/void",
    response_model=HistoricalResponse,
)
async def void_historical(
    student_id: UUID,
    record_id: UUID,
    body: VoidRequest,
    principal: SchoolPrincipal,
    uc: UseCasesDep,
) -> HistoricalResponse:
    view = await uc.conduct.void_historical(principal, student_id, record_id, reason=body.reason)
    return HistoricalResponse.model_validate(view)
