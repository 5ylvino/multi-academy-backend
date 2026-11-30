"""Teachers as tutors.

Teachers (``tutoring:offer``) publish a tutor profile; leaders (``tutor:manage``) list it or take it
down. Students, and parents for their own child (``tutoring:book``), see listed tutors, get
recommendations for a subject and topic with the reasons, and book sessions. The tutor accepts or
declines, either side can cancel before the start, the tutor records how it went and the family
rates it.

Everything here needs the ``tutoring.teachers`` feature on the school's plan.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import AwareDatetime, Field

from app.domain.tutoring.tutors import BookingStatus, ProfileStatus, Where
from app.presentation.http.dependencies.auth import SchoolPrincipal, require_feature
from app.presentation.http.dependencies.context import UseCasesDep
from app.presentation.http.v1.schemas import ApiModel
from app.use_cases.tutoring.teachers import ProfileInput

FEATURE = "tutoring.teachers"

router = APIRouter(dependencies=[Depends(require_feature(FEATURE))])


class ProfileRequest(ApiModel):
    headline: str = Field(min_length=3, max_length=120, examples=["WAEC maths, made calm"])
    bio: str = Field(min_length=1, max_length=2000)
    specialisations: list[Annotated[str, Field(min_length=2, max_length=60)]] = Field(
        default_factory=list, max_length=10, examples=[["WAEC preparation", "Algebra"]]
    )
    subject_ids: list[UUID] = Field(min_length=1, max_length=15)
    fee_minor: int = Field(ge=0, le=10_000_000, description="Per hour, in kobo")
    modes: list[Where] = Field(min_length=1, max_length=2)


class AvailabilityRequest(ApiModel):
    taking_bookings: bool


class ReviewRequest(ApiModel):
    approve: bool
    note: str | None = Field(default=None, max_length=300)


class SubjectModel(ApiModel):
    id: UUID
    name: str
    school_level: str


class ProfileModel(ApiModel):
    user_id: UUID
    name: str
    headline: str
    bio: str
    specialisations: list[str]
    subjects: list[SubjectModel]
    levels: list[str]
    fee_minor: int
    currency: str
    modes: list[str]
    status: str
    review_note: str | None
    rating_average: float | None
    ratings: int


class BookingRequest(ApiModel):
    tutor_id: UUID
    learner_id: UUID | None = Field(default=None, description="A parent's child; students omit it")
    subject_id: UUID
    topic: str = Field(min_length=1, max_length=160)
    starts_at: AwareDatetime
    minutes: int = Field(ge=30, le=180, multiple_of=15)
    where: Where
    note: str = Field(default="", max_length=500)


class DecisionRequest(ApiModel):
    accept: bool
    reason: str | None = Field(default=None, max_length=300)


class FinishRequest(ApiModel):
    attended: bool


class RatingRequest(ApiModel):
    stars: int = Field(ge=1, le=5)
    review: str = Field(default="", max_length=500)


class BookingModel(ApiModel):
    id: UUID
    tutor_id: UUID
    tutor_name: str
    learner_id: UUID
    learner_name: str
    requested_by: UUID
    subject_id: UUID
    subject: str
    topic: str
    starts_at: datetime
    minutes: int
    where: str
    note: str
    fee_minor: int
    currency: str
    status: str
    decline_reason: str | None
    rating: int | None
    review: str | None
    created_at: datetime


class BookingPage(ApiModel):
    items: list[BookingModel]
    next_cursor: str | None


class RecommendationModel(ApiModel):
    user_id: UUID
    name: str
    headline: str | None
    score: float
    reasons: list[str]
    can_book: bool
    fee_minor: int | None
    currency: str


@router.get("/profile/me", response_model=ProfileModel | None)
async def my_profile(principal: SchoolPrincipal, uc: UseCasesDep) -> ProfileModel | None:
    view = await uc.teacher_tutoring.my_profile(principal)
    return ProfileModel.model_validate(view) if view else None


@router.put("/profile/me", response_model=ProfileModel)
async def save_my_profile(
    body: ProfileRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> ProfileModel:
    data = ProfileInput(
        headline=body.headline,
        bio=body.bio,
        specialisations=body.specialisations,
        subject_ids=body.subject_ids,
        fee_minor=body.fee_minor,
        modes=body.modes,
    )
    return ProfileModel.model_validate(await uc.teacher_tutoring.save_my_profile(principal, data))


@router.put("/profile/me/availability", response_model=ProfileModel)
async def set_availability(
    body: AvailabilityRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> ProfileModel:
    view = await uc.teacher_tutoring.set_my_availability(
        principal, taking_bookings=body.taking_bookings
    )
    return ProfileModel.model_validate(view)


@router.get("/teachers", response_model=list[ProfileModel])
async def list_tutors(
    principal: SchoolPrincipal,
    uc: UseCasesDep,
    status: Annotated[ProfileStatus | None, Query()] = None,
    subject_id: Annotated[UUID | None, Query()] = None,
) -> list[ProfileModel]:
    found = await uc.teacher_tutoring.profiles(principal, status=status, subject_id=subject_id)
    return [ProfileModel.model_validate(p) for p in found]


@router.get("/teachers/recommended", response_model=list[RecommendationModel])
async def recommended(
    principal: SchoolPrincipal,
    uc: UseCasesDep,
    subject_id: Annotated[UUID, Query()],
    topic: Annotated[str, Query(max_length=160)] = "",
    learner_id: Annotated[UUID | None, Query()] = None,
) -> list[RecommendationModel]:
    found = await uc.teacher_tutoring.recommend(
        principal, learner_id=learner_id, subject_id=subject_id, topic=topic
    )
    return [RecommendationModel.model_validate(r) for r in found]


@router.post("/teachers/{user_id}/review", response_model=ProfileModel)
async def review_tutor(
    user_id: UUID, body: ReviewRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> ProfileModel:
    view = await uc.teacher_tutoring.review(
        principal, user_id, approve=body.approve, note=body.note
    )
    return ProfileModel.model_validate(view)


@router.post("/bookings", response_model=BookingModel, status_code=201)
async def request_booking(
    body: BookingRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> BookingModel:
    view = await uc.teacher_tutoring.request(
        principal,
        tutor_id=body.tutor_id,
        learner_id=body.learner_id,
        subject_id=body.subject_id,
        topic=body.topic,
        starts_at=body.starts_at,
        minutes=body.minutes,
        where=body.where,
        note=body.note,
    )
    return BookingModel.model_validate(view)


@router.get("/bookings", response_model=BookingPage)
async def list_bookings(
    principal: SchoolPrincipal,
    uc: UseCasesDep,
    as_tutor: Annotated[bool, Query(description="Sessions families booked with me")] = False,
    learner_id: Annotated[UUID | None, Query()] = None,
    status: Annotated[BookingStatus | None, Query()] = None,
    cursor: Annotated[str | None, Query(max_length=100)] = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
) -> BookingPage:
    page = await uc.teacher_tutoring.bookings(
        principal,
        as_tutor=as_tutor,
        learner_id=learner_id,
        status=status,
        cursor=cursor,
        limit=limit,
    )
    return BookingPage(
        items=[BookingModel.model_validate(b) for b in page.items], next_cursor=page.next_cursor
    )


@router.post("/bookings/{booking_id}/decision", response_model=BookingModel)
async def decide_booking(
    booking_id: UUID, body: DecisionRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> BookingModel:
    view = await uc.teacher_tutoring.decide(
        principal, booking_id, accept=body.accept, reason=body.reason
    )
    return BookingModel.model_validate(view)


@router.post("/bookings/{booking_id}/cancel", response_model=BookingModel)
async def cancel_booking(
    booking_id: UUID, principal: SchoolPrincipal, uc: UseCasesDep
) -> BookingModel:
    return BookingModel.model_validate(await uc.teacher_tutoring.cancel(principal, booking_id))


@router.post("/bookings/{booking_id}/finish", response_model=BookingModel)
async def finish_booking(
    booking_id: UUID, body: FinishRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> BookingModel:
    view = await uc.teacher_tutoring.finish(principal, booking_id, attended=body.attended)
    return BookingModel.model_validate(view)


@router.post("/bookings/{booking_id}/rating", response_model=BookingModel)
async def rate_booking(
    booking_id: UUID, body: RatingRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> BookingModel:
    view = await uc.teacher_tutoring.rate(
        principal, booking_id, stars=body.stars, review=body.review
    )
    return BookingModel.model_validate(view)
