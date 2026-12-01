"""The school's levels (Creche, Nursery 1, ... SS 3): read by everyone, edited by leaders."""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Path, Query
from pydantic import Field

from app.presentation.http.dependencies.auth import SchoolPrincipal
from app.presentation.http.dependencies.context import UseCasesDep
from app.presentation.http.v1.schemas import LEVEL_PATTERN, ApiModel, LevelCode

router = APIRouter(tags=["academics"])

Stage = Literal["early_childhood", "primary", "lower_secondary", "upper_secondary"]
CodePath = Annotated[str, Path(pattern=LEVEL_PATTERN)]


class GradeLevelResponse(ApiModel):
    code: str = Field(description="Never changes once created.")
    name: str
    ordinal: int = Field(description="Order in the school, youngest first. Promotion follows it.")
    stage: str = Field(
        description="ISCED stage: early_childhood, primary, lower_secondary or upper_secondary."
    )
    section_id: UUID
    active: bool


class AddGradeLevelRequest(ApiModel):
    code: LevelCode
    name: str = Field(min_length=1, max_length=60)
    stage: Stage
    section_id: UUID
    after: LevelCode | None = Field(
        default=None, description="The level it follows; omit to put it first."
    )


class UpdateGradeLevelRequest(ApiModel):
    name: str | None = Field(default=None, min_length=1, max_length=60)
    stage: Stage | None = None


class ReorderGradeLevelsRequest(ApiModel):
    codes: list[LevelCode] = Field(min_length=1, max_length=30, description="Youngest first.")


@router.get("/grade-levels", response_model=list[GradeLevelResponse])
async def list_grade_levels(
    principal: SchoolPrincipal,
    uc: UseCasesDep,
    include_retired: Annotated[bool, Query()] = False,
) -> list[GradeLevelResponse]:
    views = await uc.grade_levels.list_all(principal, include_retired=include_retired)
    return [GradeLevelResponse.model_validate(v) for v in views]


@router.post("/grade-levels", response_model=list[GradeLevelResponse], status_code=201)
async def add_grade_level(
    body: AddGradeLevelRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> list[GradeLevelResponse]:
    """Add a level (for example "Year 7" or "Pre-Nursery") in a section, after another level."""
    views = await uc.grade_levels.add(
        principal,
        code=body.code,
        name=body.name,
        stage=body.stage,
        section_id=body.section_id,
        after=body.after,
    )
    return [GradeLevelResponse.model_validate(v) for v in views]


@router.patch("/grade-levels/{code}", response_model=list[GradeLevelResponse])
async def update_grade_level(
    code: CodePath, body: UpdateGradeLevelRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> list[GradeLevelResponse]:
    views = await uc.grade_levels.update(principal, code, name=body.name, stage=body.stage)
    return [GradeLevelResponse.model_validate(v) for v in views]


@router.put("/grade-levels/order", response_model=list[GradeLevelResponse])
async def reorder_grade_levels(
    body: ReorderGradeLevelsRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> list[GradeLevelResponse]:
    views = await uc.grade_levels.reorder(principal, list(body.codes))
    return [GradeLevelResponse.model_validate(v) for v in views]


@router.post("/grade-levels/{code}/retire", response_model=GradeLevelResponse)
async def retire_grade_level(
    code: CodePath, principal: SchoolPrincipal, uc: UseCasesDep
) -> GradeLevelResponse:
    """Stop using a level. Refused while it has active classes. History stays."""
    return GradeLevelResponse.model_validate(
        await uc.grade_levels.set_active(principal, code, active=False)
    )


@router.post("/grade-levels/{code}/restore", response_model=GradeLevelResponse)
async def restore_grade_level(
    code: CodePath, principal: SchoolPrincipal, uc: UseCasesDep
) -> GradeLevelResponse:
    return GradeLevelResponse.model_validate(
        await uc.grade_levels.set_active(principal, code, active=True)
    )
