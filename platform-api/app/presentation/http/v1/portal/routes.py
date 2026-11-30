"""The home screen for every school user, in one call."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter

from app.presentation.http.dependencies.auth import SchoolPrincipal
from app.presentation.http.dependencies.context import UseCasesDep
from app.presentation.http.v1.schemas import ApiModel

router = APIRouter(prefix="/portal", tags=["home"])


class MoneyModel(ApiModel):
    minor: int
    currency: str


class ReportCardModel(ApiModel):
    term_id: UUID
    term_name: str
    average: Decimal | float | str | None
    position: int | None
    out_of: int | None


class ChildModel(ApiModel):
    student_id: UUID
    full_name: str
    class_id: UUID | None
    class_name: str | None
    today: str | None
    term_attendance_rate: float | None
    days_absent: int
    fees_due: MoneyModel | None
    latest_report_card: ReportCardModel | None
    bus_today: str | None
    away_on_exeat: bool


class ClassModel(ApiModel):
    class_id: UUID
    name: str
    students: int
    register_taken: bool
    is_class_teacher: bool


class TeachingModel(ApiModel):
    classes: list[ClassModel]
    sheets_in_draft: int


class FinanceModel(ApiModel):
    term_name: str | None
    billed: MoneyModel
    paid: MoneyModel
    outstanding: MoneyModel
    collected_today: MoneyModel
    overdue_invoices: int
    students_owing: int
    proofs_waiting: int
    online_payments_to_check: int


class SchoolModel(ApiModel):
    students_on_roll: int
    classes: int
    registers_taken: int
    attendance_today: dict[str, int]
    staff_today: dict[str, int]
    sheets_awaiting_approval: int


class HomeResponse(ApiModel):
    """Cards are present only for the people they apply to; null means "not for you"."""

    generated_at: datetime
    today: date
    term_id: UUID | None
    term_name: str | None
    unread_announcements: int
    unread_notifications: int
    family: list[ChildModel] | None
    teaching: TeachingModel | None
    finance: FinanceModel | None
    school: SchoolModel | None
    whole_school: bool
    section_ids: list[UUID]


@router.get("/home", response_model=HomeResponse)
async def home(principal: SchoolPrincipal, uc: UseCasesDep) -> HomeResponse:
    """Everything for the signed-in person's home screen. Refreshed at most every 30 seconds."""
    return HomeResponse.model_validate(await uc.dashboards.home(principal))
