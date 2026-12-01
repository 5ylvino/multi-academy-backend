"""Guardian consent for optional processing of a child's data, and retention (NDPA 2023).

- ``GET /privacy/students/{id}/consents``: which purposes need consent, which have it, history.
- ``POST /privacy/students/{id}/consents``: a guardian agrees in the app; staff record a signed
  paper form (``note`` says where it is kept).
- ``POST /privacy/students/{id}/consents/{purpose}/withdraw``: withdraw; ``erase`` also deletes
  what the processing produced (the child's AI tutor conversations).
- ``GET`` / ``PATCH /privacy/retention``: how long finished records are kept.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, status
from pydantic import Field

from app.domain.privacy.consent import ConsentPurpose
from app.presentation.http.dependencies.auth import SchoolPrincipal
from app.presentation.http.dependencies.context import UseCasesDep
from app.presentation.http.v1.schemas import ApiModel

router = APIRouter(prefix="/privacy", tags=["privacy"])


class ConsentModel(ApiModel):
    id: UUID
    purpose: ConsentPurpose
    method: str
    given_by: UUID
    note: str | None
    given_at: datetime
    withdrawn_at: datetime | None
    withdrawn_by: UUID | None
    active: bool


class PurposeStatusModel(ApiModel):
    purpose: ConsentPurpose
    required: bool
    given: bool


class StudentConsentsModel(ApiModel):
    student_id: UUID
    purposes: list[PurposeStatusModel]
    history: list[ConsentModel]


class GiveConsentRequest(ApiModel):
    purpose: ConsentPurpose
    note: str | None = Field(default=None, max_length=280)


class WithdrawRequest(ApiModel):
    erase: bool = False


class WithdrawalModel(ApiModel):
    consent: ConsentModel
    erased_sessions: int


class RetentionModel(ApiModel):
    tutor_conversation_days: int
    read_notification_days: int


class RetentionRequest(ApiModel):
    """Only the fields sent change."""

    tutor_conversation_days: int | None = None
    read_notification_days: int | None = None


@router.get("/students/{student_id}/consents", response_model=StudentConsentsModel)
async def consents(
    student_id: UUID, principal: SchoolPrincipal, uc: UseCasesDep
) -> StudentConsentsModel:
    view = await uc.privacy_consents.status(principal, student_id)
    return StudentConsentsModel.model_validate(view)


@router.post(
    "/students/{student_id}/consents",
    response_model=ConsentModel,
    status_code=status.HTTP_201_CREATED,
)
async def give_consent(
    student_id: UUID, body: GiveConsentRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> ConsentModel:
    view = await uc.privacy_consents.give(
        principal, student_id, purpose=body.purpose, note=body.note
    )
    return ConsentModel.model_validate(view)


@router.post("/students/{student_id}/consents/{purpose}/withdraw", response_model=WithdrawalModel)
async def withdraw_consent(
    student_id: UUID,
    purpose: ConsentPurpose,
    body: WithdrawRequest,
    principal: SchoolPrincipal,
    uc: UseCasesDep,
) -> WithdrawalModel:
    view = await uc.privacy_consents.withdraw(
        principal, student_id, purpose=purpose, erase=body.erase
    )
    return WithdrawalModel.model_validate(view)


@router.get("/retention", response_model=RetentionModel)
async def retention(principal: SchoolPrincipal, uc: UseCasesDep) -> RetentionModel:
    return RetentionModel.model_validate(await uc.retention.settings(principal))


@router.patch("/retention", response_model=RetentionModel)
async def update_retention(
    body: RetentionRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> RetentionModel:
    view = await uc.retention.update(
        principal,
        tutor_conversation_days=body.tutor_conversation_days,
        read_notification_days=body.read_notification_days,
    )
    return RetentionModel.model_validate(view)
