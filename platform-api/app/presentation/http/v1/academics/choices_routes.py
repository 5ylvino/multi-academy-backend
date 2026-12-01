"""Subject combinations (Science, Arts, Commercial) and the electives each student takes."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, status
from pydantic import Field

from app.presentation.http.dependencies.auth import SchoolPrincipal
from app.presentation.http.dependencies.context import UseCasesDep
from app.presentation.http.v1.schemas import ApiModel

router = APIRouter(prefix="/academics", tags=["academics"])

SubjectCode = Annotated[str, Field(min_length=1, max_length=32)]


class CombinationResponse(ApiModel):
    id: UUID
    name: str
    description: str
    subject_codes: list[str] = Field(
        description="Elective subject codes. Each level's subject with that code is included."
    )
    active: bool


class AddCombinationRequest(ApiModel):
    name: str = Field(min_length=1, max_length=60, examples=["Science"])
    description: str = Field(default="", max_length=500)
    subject_codes: list[SubjectCode] = Field(
        min_length=1, max_length=15, examples=[["PHY", "CHE", "BIO", "FMA"]]
    )


class UpdateCombinationRequest(ApiModel):
    name: str | None = Field(default=None, min_length=1, max_length=60)
    description: str | None = Field(default=None, max_length=500)
    subject_codes: list[SubjectCode] | None = Field(default=None, min_length=1, max_length=15)
    active: bool | None = Field(default=None, description="false retires it; true brings it back.")


class ElectiveModel(ApiModel):
    id: UUID
    code: str
    name: str


class StudentChoiceModel(ApiModel):
    student_id: UUID
    student_name: str
    combination_id: UUID | None
    combination_name: str | None
    subject_ids: list[UUID]


class ClassChoicesResponse(ApiModel):
    class_id: UUID
    class_name: str
    session_id: UUID
    electives: list[ElectiveModel]
    students: list[StudentChoiceModel]


class SetChoicesRequest(ApiModel):
    student_ids: list[UUID] = Field(min_length=1, max_length=200)
    combination_id: UUID | None = Field(
        default=None, description="Adds the combination's electives that this class offers."
    )
    subject_ids: list[UUID] = Field(
        default_factory=list,
        max_length=30,
        description="Extra electives, on top of the combination.",
    )


@router.get("/combinations", response_model=list[CombinationResponse])
async def list_combinations(
    principal: SchoolPrincipal,
    uc: UseCasesDep,
    include_retired: Annotated[bool, Query()] = False,
) -> list[CombinationResponse]:
    views = await uc.subject_choices.combinations(principal, include_retired=include_retired)
    return [CombinationResponse.model_validate(v) for v in views]


@router.post(
    "/combinations", response_model=CombinationResponse, status_code=status.HTTP_201_CREATED
)
async def add_combination(
    body: AddCombinationRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> CombinationResponse:
    view = await uc.subject_choices.add_combination(
        principal, name=body.name, description=body.description, subject_codes=body.subject_codes
    )
    return CombinationResponse.model_validate(view)


@router.patch("/combinations/{combination_id}", response_model=CombinationResponse)
async def update_combination(
    combination_id: UUID,
    body: UpdateCombinationRequest,
    principal: SchoolPrincipal,
    uc: UseCasesDep,
) -> CombinationResponse:
    view = await uc.subject_choices.update_combination(
        principal,
        combination_id,
        name=body.name,
        description=body.description,
        subject_codes=body.subject_codes,
        active=body.active,
    )
    return CombinationResponse.model_validate(view)


@router.get("/classes/{class_id}/subject-choices", response_model=ClassChoicesResponse)
async def class_choices(
    class_id: UUID, principal: SchoolPrincipal, uc: UseCasesDep
) -> ClassChoicesResponse:
    view = await uc.subject_choices.class_choices(principal, class_id)
    return ClassChoicesResponse.model_validate(view)


@router.put("/classes/{class_id}/subject-choices", response_model=ClassChoicesResponse)
async def set_choices(
    class_id: UUID, body: SetChoicesRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> ClassChoicesResponse:
    view = await uc.subject_choices.set_choices(
        principal,
        class_id,
        student_ids=body.student_ids,
        combination_id=body.combination_id,
        subject_ids=body.subject_ids,
    )
    return ClassChoicesResponse.model_validate(view)
