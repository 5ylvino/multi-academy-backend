"""Consent slips: leaders draft and send, parents agree or decline for their children."""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Query
from pydantic import AwareDatetime, Field

from app.domain.consent.slips import SlipKind, SlipStatus
from app.presentation.http.dependencies.auth import SchoolPrincipal
from app.presentation.http.dependencies.context import UseCasesDep
from app.presentation.http.v1.schemas import ApiModel
from app.use_cases.consent.slips import SlipInput

router = APIRouter(prefix="/consent", tags=["consent"])


class SlipRequest(ApiModel):
    title: str = Field(min_length=3, max_length=150, examples=["Trip to the National Museum"])
    details: str = Field(min_length=1, max_length=5000)
    kind: Literal["trip", "event", "medical", "media", "other"]
    class_ids: list[UUID] = Field(min_length=1, max_length=30)
    respond_by: AwareDatetime
    event_on: date | None = None

    def to_input(self) -> SlipInput:
        return SlipInput(
            title=self.title,
            details=self.details,
            kind=SlipKind(self.kind),
            class_ids=frozenset(self.class_ids),
            respond_by=self.respond_by,
            event_on=self.event_on,
        )


class ReplyModel(ApiModel):
    student_id: UUID
    student_name: str
    class_id: UUID
    answer: str
    answered_by: UUID | None
    answered_by_name: str | None
    answered_at: datetime | None
    note: str | None


class SlipResponse(ApiModel):
    id: UUID
    title: str
    details: str
    kind: str
    school_level: str
    class_ids: list[UUID]
    event_on: date | None
    respond_by: datetime
    status: str
    accepting: bool
    created_by: UUID
    created_at: datetime
    sent_at: datetime | None
    closed_at: datetime | None
    given: int
    declined: int
    pending: int
    replies: list[ReplyModel] | None


class SlipPage(ApiModel):
    items: list[SlipResponse]
    next_cursor: str | None


class FamilySlipModel(ApiModel):
    id: UUID
    title: str
    details: str
    kind: str
    event_on: date | None
    respond_by: datetime
    status: str
    student_id: UUID
    student_name: str
    answer: str
    answered_at: datetime | None
    note: str | None
    can_answer: bool


class AnswerRequest(ApiModel):
    student_id: UUID
    agree: bool
    note: str | None = Field(
        default=None, max_length=500, examples=["He has asthma; inhaler packed."]
    )


@router.post("/slips", response_model=SlipResponse, status_code=201)
async def draft_slip(
    body: SlipRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> SlipResponse:
    return SlipResponse.model_validate(await uc.consent_slips.create(principal, body.to_input()))


@router.get("/slips", response_model=SlipPage)
async def list_slips(
    principal: SchoolPrincipal,
    uc: UseCasesDep,
    status: Annotated[Literal["draft", "open", "closed", "cancelled"] | None, Query()] = None,
    cursor: Annotated[str | None, Query(max_length=100)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> SlipPage:
    page = await uc.consent_slips.list_slips(
        principal, status=SlipStatus(status) if status else None, cursor=cursor, limit=limit
    )
    return SlipPage(
        items=[SlipResponse.model_validate(s) for s in page.items], next_cursor=page.next_cursor
    )


@router.get("/slips/{slip_id}", response_model=SlipResponse)
async def get_slip(slip_id: UUID, principal: SchoolPrincipal, uc: UseCasesDep) -> SlipResponse:
    """With every answer for leaders, and the class's answers for its class teacher."""
    return SlipResponse.model_validate(await uc.consent_slips.get(principal, slip_id))


@router.put("/slips/{slip_id}", response_model=SlipResponse)
async def update_slip(
    slip_id: UUID, body: SlipRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> SlipResponse:
    view = await uc.consent_slips.update(principal, slip_id, body.to_input())
    return SlipResponse.model_validate(view)


@router.post("/slips/{slip_id}/send", response_model=SlipResponse)
async def send_slip(slip_id: UUID, principal: SchoolPrincipal, uc: UseCasesDep) -> SlipResponse:
    """Asks about every current student of the classes and tells their parents."""
    return SlipResponse.model_validate(await uc.consent_slips.send(principal, slip_id))


@router.post("/slips/{slip_id}/remind", response_model=SlipResponse)
async def remind(slip_id: UUID, principal: SchoolPrincipal, uc: UseCasesDep) -> SlipResponse:
    """Reminds parents who haven't answered; at most once a day."""
    return SlipResponse.model_validate(await uc.consent_slips.remind(principal, slip_id))


@router.post("/slips/{slip_id}/close", response_model=SlipResponse)
async def close_slip(slip_id: UUID, principal: SchoolPrincipal, uc: UseCasesDep) -> SlipResponse:
    return SlipResponse.model_validate(await uc.consent_slips.close(principal, slip_id))


@router.post("/slips/{slip_id}/cancel", response_model=SlipResponse)
async def cancel_slip(slip_id: UUID, principal: SchoolPrincipal, uc: UseCasesDep) -> SlipResponse:
    return SlipResponse.model_validate(await uc.consent_slips.cancel(principal, slip_id))


@router.get("/mine", response_model=list[FamilySlipModel])
async def family_slips(principal: SchoolPrincipal, uc: UseCasesDep) -> list[FamilySlipModel]:
    """A parent's children's slips, or a student's own."""
    return [FamilySlipModel.model_validate(v) for v in await uc.consent_slips.for_family(principal)]


@router.post("/slips/{slip_id}/answer", response_model=FamilySlipModel)
async def answer(
    slip_id: UUID, body: AnswerRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> FamilySlipModel:
    """A parent agrees or declines for their child; they may change it until the reply-by time."""
    view = await uc.consent_slips.respond(
        principal, slip_id, student_id=body.student_id, agree=body.agree, note=body.note
    )
    return FamilySlipModel.model_validate(view)
