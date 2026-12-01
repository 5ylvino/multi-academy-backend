"""School insights.

- Students who need attention (``insights.at_risk`` feature): class teachers for their classes,
  leaders with ``results:view_all`` for their part of the school. Each student comes with the
  reasons (attendance this term, the latest released results).
- Report card comment drafts (``ai.report_comments`` feature): the class teacher, or a head for
  the head's comment, gets a draft per student to edit and save through the comment route.
  Nothing is saved here.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import Field

from app.domain.insights.risk import Level
from app.presentation.http.dependencies.auth import SchoolPrincipal, require_feature
from app.presentation.http.dependencies.context import UseCasesDep
from app.presentation.http.v1.schemas import ApiModel
from app.use_cases.insights.comments import Which

router = APIRouter(prefix="/insights", tags=["insights"])


class FlagModel(ApiModel):
    area: str
    level: str
    reason: str


class StudentRiskModel(ApiModel):
    student_id: UUID
    name: str
    class_id: UUID
    class_name: str
    level: str
    flags: list[FlagModel]


class AtRiskModel(ApiModel):
    term_id: UUID
    term_name: str
    as_of: date
    students_checked: int
    high: int
    medium: int
    students: list[StudentRiskModel]


class DraftRequest(ApiModel):
    term_id: UUID
    class_id: UUID
    which: Which = Which.TEACHER
    student_ids: list[UUID] | None = Field(
        default=None, max_length=60, description="Leave out for the whole class"
    )


class DraftModel(ApiModel):
    student_id: UUID
    name: str
    current: str | None
    draft: str | None = Field(description="Null when no draft could be written; try again")


class DraftsModel(ApiModel):
    term_id: UUID
    class_id: UUID
    which: str
    drafts: list[DraftModel]


@router.get(
    "/at-risk",
    response_model=AtRiskModel,
    dependencies=[Depends(require_feature("insights.at_risk"))],
)
async def at_risk(
    principal: SchoolPrincipal,
    uc: UseCasesDep,
    class_id: Annotated[UUID | None, Query()] = None,
    level: Annotated[Level | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> AtRiskModel:
    report = await uc.at_risk.report(principal, class_id=class_id, level=level, limit=limit)
    return AtRiskModel.model_validate(report)


@router.post(
    "/comment-drafts",
    response_model=DraftsModel,
    dependencies=[Depends(require_feature("ai.report_comments"))],
)
async def comment_drafts(
    body: DraftRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> DraftsModel:
    view = await uc.comment_drafts.draft(
        principal,
        term_id=body.term_id,
        class_id=body.class_id,
        which=body.which,
        student_ids=body.student_ids,
    )
    return DraftsModel.model_validate(view)
