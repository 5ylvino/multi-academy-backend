"""Timetables, the school calendar, lesson notes and end-of-session promotion.

Times are 24-hour ``HH:MM`` in the school's own time zone; days run 1 (Monday) to 7.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Query
from pydantic import Field

from app.domain.academics.promotion import MAX_BATCH, Outcome
from app.domain.planning.calendar import EventCategory
from app.domain.planning.lesson_notes import NoteStatus
from app.domain.planning.timetable import MAX_PERIODS
from app.presentation.http.dependencies.auth import SchoolPrincipal
from app.presentation.http.dependencies.context import UseCasesDep
from app.presentation.http.v1.schemas import LEVEL_PATTERN, ApiModel, LevelCode
from app.use_cases.academics.promotion import DecisionInput
from app.use_cases.planning.calendar import EventInput
from app.use_cases.planning.lesson_notes import NoteInput
from app.use_cases.planning.timetable import PeriodInput

router = APIRouter(tags=["planning"])

Time = Annotated[str, Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$", examples=["08:30"])]


# ---- timetables ----------------------------------------------------------------------------------


class PeriodRequest(ApiModel):
    day: int = Field(ge=1, le=7)
    start: Time
    end: Time
    subject_id: UUID | None = None
    teacher_id: UUID | None = Field(
        default=None, description="Left out: the subject's teacher in this class."
    )
    label: str | None = Field(default=None, max_length=60, examples=["Break"])
    room: str | None = Field(default=None, max_length=40)
    meeting_url: str | None = Field(
        default=None,
        max_length=500,
        description="https link to a Zoom, Google Meet, Teams, Jitsi or Whereby meeting.",
    )


class TimetableRequest(ApiModel):
    periods: list[PeriodRequest] = Field(max_length=MAX_PERIODS)


class PeriodModel(ApiModel):
    id: UUID
    day: int
    day_name: str
    start: str
    end: str
    subject_id: UUID | None
    subject_name: str | None
    teacher_id: UUID | None
    teacher_name: str | None
    label: str | None
    room: str | None
    class_id: UUID | None
    class_name: str | None
    elective: bool = Field(description="Runs beside other electives; only its takers attend.")
    meeting_url: str | None


class TimetableResponse(ApiModel):
    term_id: UUID
    class_id: UUID | None
    class_name: str | None
    teacher_id: UUID | None
    periods: list[PeriodModel]


@router.put("/timetables/classes/{class_id}", response_model=TimetableResponse)
async def set_class_timetable(
    class_id: UUID,
    body: TimetableRequest,
    principal: SchoolPrincipal,
    uc: UseCasesDep,
    term_id: Annotated[UUID | None, Query(description="Default: the current term")] = None,
) -> TimetableResponse:
    """Replaces the class's whole week. Refused if periods overlap or a teacher would be in two
    classes at once."""
    view = await uc.timetables.set_class_week(
        principal,
        class_id=class_id,
        term_id=term_id,
        periods=[PeriodInput(**p.model_dump()) for p in body.periods],
    )
    return TimetableResponse.model_validate(view)


@router.get("/timetables/classes/{class_id}", response_model=TimetableResponse)
async def class_timetable(
    class_id: UUID,
    principal: SchoolPrincipal,
    uc: UseCasesDep,
    term_id: Annotated[UUID | None, Query()] = None,
) -> TimetableResponse:
    view = await uc.timetables.class_week(principal, class_id=class_id, term_id=term_id)
    return TimetableResponse.model_validate(view)


@router.get("/timetables/me", response_model=TimetableResponse)
async def my_timetable(
    principal: SchoolPrincipal,
    uc: UseCasesDep,
    term_id: Annotated[UUID | None, Query()] = None,
    student_id: Annotated[UUID | None, Query(description="A parent's child")] = None,
) -> TimetableResponse:
    """A teacher's week across classes, or a student's (or child's) class week."""
    view = await uc.timetables.my_week(principal, term_id=term_id, student_id=student_id)
    return TimetableResponse.model_validate(view)


# ---- calendar ------------------------------------------------------------------------------------


class EventRequest(ApiModel):
    title: str = Field(min_length=2, max_length=120)
    category: Literal["holiday", "break", "exam", "event", "meeting", "closure", "other"]
    starts_on: date
    ends_on: date | None = None
    start_time: Time | None = None
    end_time: Time | None = None
    levels: list[LevelCode] = Field(
        default_factory=list, max_length=3, description="Empty: the whole school."
    )
    description: str | None = Field(default=None, max_length=2000)

    def to_input(self) -> EventInput:
        return EventInput(
            title=self.title,
            category=EventCategory(self.category),
            starts_on=self.starts_on,
            ends_on=self.ends_on,
            start_time=self.start_time,
            end_time=self.end_time,
            levels=frozenset(self.levels),
            description=self.description,
        )


class EventResponse(ApiModel):
    id: UUID
    title: str
    description: str | None
    category: str
    starts_on: date
    ends_on: date
    start_time: str | None
    end_time: str | None
    all_day: bool
    levels: list[str]
    created_by: UUID
    updated_at: datetime
    cancelled: bool


class TermDatesModel(ApiModel):
    id: UUID
    name: str
    session_name: str
    starts_on: date
    ends_on: date


class CalendarResponse(ApiModel):
    starts_on: date
    ends_on: date
    events: list[EventResponse]
    terms: list[TermDatesModel]


@router.get("/calendar", response_model=CalendarResponse)
async def school_calendar(
    principal: SchoolPrincipal,
    uc: UseCasesDep,
    start: Annotated[date, Query(alias="from")],
    end: Annotated[date, Query(alias="to")],
    level: Annotated[str | None, Query(pattern=LEVEL_PATTERN)] = None,
) -> CalendarResponse:
    """Events and term dates in the range (at most 400 days), for the levels you follow."""
    view = await uc.school_calendar.between(principal, starts_on=start, ends_on=end, level=level)
    return CalendarResponse.model_validate(view)


@router.post("/calendar/events", response_model=EventResponse, status_code=201)
async def create_event(
    body: EventRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> EventResponse:
    return EventResponse.model_validate(await uc.school_calendar.create(principal, body.to_input()))


@router.put("/calendar/events/{event_id}", response_model=EventResponse)
async def update_event(
    event_id: UUID, body: EventRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> EventResponse:
    view = await uc.school_calendar.update(principal, event_id, body.to_input())
    return EventResponse.model_validate(view)


@router.post("/calendar/events/{event_id}/cancel", response_model=EventResponse)
async def cancel_event(
    event_id: UUID, principal: SchoolPrincipal, uc: UseCasesDep
) -> EventResponse:
    return EventResponse.model_validate(await uc.school_calendar.cancel(principal, event_id))


# ---- lesson notes --------------------------------------------------------------------------------


class NoteBody(ApiModel):
    topic: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=20000)
    objectives: str | None = Field(default=None, max_length=4000)
    resources: str | None = Field(default=None, max_length=2000)

    def to_input(self) -> NoteInput:
        return NoteInput(
            topic=self.topic,
            content=self.content,
            objectives=self.objectives,
            resources=self.resources,
        )


class NewNoteRequest(NoteBody):
    class_id: UUID
    subject_id: UUID
    term_id: UUID | None = None
    week: int = Field(ge=1, le=20)


class ReviewRequest(ApiModel):
    approve: bool
    comment: str | None = Field(
        default=None, max_length=2000, description="Required when sending a note back."
    )


class NoteResponse(ApiModel):
    id: UUID
    class_id: UUID
    subject_id: UUID
    term_id: UUID
    week: int
    topic: str
    objectives: str | None
    content: str
    resources: str | None
    status: str
    author_id: UUID
    author_name: str | None
    created_at: datetime
    updated_at: datetime
    submitted_at: datetime | None
    reviewed_by: UUID | None
    reviewed_at: datetime | None
    review_comment: str | None
    version: int


@router.post("/lesson-notes", response_model=NoteResponse, status_code=201)
async def create_note(
    body: NewNoteRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> NoteResponse:
    view = await uc.lesson_notes.create(
        principal,
        class_id=body.class_id,
        subject_id=body.subject_id,
        term_id=body.term_id,
        week=body.week,
        data=body.to_input(),
    )
    return NoteResponse.model_validate(view)


@router.get("/lesson-notes", response_model=list[NoteResponse])
async def list_notes(
    principal: SchoolPrincipal,
    uc: UseCasesDep,
    term_id: Annotated[UUID | None, Query()] = None,
    class_id: Annotated[UUID | None, Query()] = None,
    subject_id: Annotated[UUID | None, Query()] = None,
    status: Annotated[Literal["draft", "submitted", "approved", "returned"] | None, Query()] = None,
    mine: Annotated[bool, Query(description="Only notes you wrote")] = False,
    student_id: Annotated[UUID | None, Query(description="A parent's child")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> list[NoteResponse]:
    views = await uc.lesson_notes.list_notes(
        principal,
        term_id=term_id,
        class_id=class_id,
        subject_id=subject_id,
        status=NoteStatus(status) if status else None,
        mine=mine,
        student_id=student_id,
        limit=limit,
    )
    return [NoteResponse.model_validate(v) for v in views]


@router.get("/lesson-notes/{note_id}", response_model=NoteResponse)
async def get_note(note_id: UUID, principal: SchoolPrincipal, uc: UseCasesDep) -> NoteResponse:
    return NoteResponse.model_validate(await uc.lesson_notes.get(principal, note_id))


@router.put("/lesson-notes/{note_id}", response_model=NoteResponse)
async def update_note(
    note_id: UUID, body: NoteBody, principal: SchoolPrincipal, uc: UseCasesDep
) -> NoteResponse:
    view = await uc.lesson_notes.update(principal, note_id, body.to_input())
    return NoteResponse.model_validate(view)


@router.post("/lesson-notes/{note_id}/submit", response_model=NoteResponse)
async def submit_note(note_id: UUID, principal: SchoolPrincipal, uc: UseCasesDep) -> NoteResponse:
    return NoteResponse.model_validate(await uc.lesson_notes.submit(principal, note_id))


@router.post("/lesson-notes/{note_id}/review", response_model=NoteResponse)
async def review_note(
    note_id: UUID, body: ReviewRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> NoteResponse:
    view = await uc.lesson_notes.review(
        principal, note_id, approve=body.approve, comment=body.comment
    )
    return NoteResponse.model_validate(view)


# ---- promotion -----------------------------------------------------------------------------------


class PromotionModel(ApiModel):
    id: UUID
    student_id: UUID
    from_session_id: UUID
    from_class_id: UUID
    outcome: str
    to_session_id: UUID
    to_class_id: UUID | None
    enrolment_id: UUID | None
    average: Decimal | None
    note: str | None
    decided_by: UUID
    decided_at: datetime


class StandingModel(ApiModel):
    student_id: UUID
    name: str
    average: Decimal | None
    terms_counted: int
    suggested: str | None = Field(
        description="promote or repeat from the session average against the pass mark; "
        "graduate instead of promote in the school's last level."
    )
    decision: PromotionModel | None


class NextClassModel(ApiModel):
    id: UUID
    name: str


class PromotionSheetResponse(ApiModel):
    class_id: UUID
    class_name: str
    grade_level: str
    next_level: str | None = Field(description="The level students move up to; null at the last.")
    next_level_name: str | None
    next_classes: list[NextClassModel] = Field(description="Active classes of the next level.")
    session_id: UUID
    session_name: str
    pass_mark: Decimal
    students: list[StandingModel]


class DecisionRequest(ApiModel):
    student_id: UUID
    outcome: Literal["promote", "repeat", "graduate", "leave"]
    to_class_id: UUID | None = Field(
        default=None, description="Promote: the new class. Repeat: this class again."
    )
    note: str | None = Field(default=None, max_length=300)


class PromotionRequest(ApiModel):
    from_session_id: UUID
    to_session_id: UUID
    decisions: list[DecisionRequest] = Field(min_length=1, max_length=MAX_BATCH)


@router.get("/promotions/classes/{class_id}", response_model=PromotionSheetResponse)
async def promotion_sheet(
    class_id: UUID,
    principal: SchoolPrincipal,
    uc: UseCasesDep,
    session_id: Annotated[UUID, Query(description="The session that is ending")],
    pass_mark: Annotated[
        Decimal | None,
        Query(
            ge=0,
            le=100,
            max_digits=5,
            decimal_places=2,
            description="Left out: the school's pass mark from its results settings.",
        ),
    ] = None,
) -> PromotionSheetResponse:
    """Each student's session average (mean of released term averages), a suggestion against
    the pass mark, and any decision already made."""
    view = await uc.promotions.sheet(
        principal, class_id=class_id, session_id=session_id, pass_mark=pass_mark
    )
    return PromotionSheetResponse.model_validate(view)


@router.post("/promotions/classes/{class_id}", response_model=list[PromotionModel])
async def decide_promotions(
    class_id: UUID, body: PromotionRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> list[PromotionModel]:
    """Records each decision and enrols promoted and repeating students in the new session.
    Sending a student again replaces their decision."""
    views = await uc.promotions.decide(
        principal,
        class_id=class_id,
        from_session_id=body.from_session_id,
        to_session_id=body.to_session_id,
        decisions=[
            DecisionInput(
                student_id=d.student_id,
                outcome=Outcome(d.outcome),
                to_class_id=d.to_class_id,
                note=d.note,
            )
            for d in body.decisions
        ],
    )
    return [PromotionModel.model_validate(v) for v in views]
