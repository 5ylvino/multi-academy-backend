"""Academic structure models: sessions, terms, classes, subjects, enrolments."""

from __future__ import annotations

from datetime import date, datetime
from uuid import UUID

from pydantic import Field

from app.presentation.http.v1.schemas import ApiModel, LevelCode


class CreateSessionRequest(ApiModel):
    name: str = Field(min_length=4, max_length=64, examples=["2026/2027"])
    starts_on: date
    ends_on: date


class CreateTermRequest(ApiModel):
    name: str | None = Field(
        default=None,
        max_length=64,
        description="Left out: 'First Term', 'Second Term', ... by the term's place in the "
        "session.",
    )
    starts_on: date
    ends_on: date


class TermResponse(ApiModel):
    id: UUID
    session_id: UUID
    number: int = Field(description="The term's place in its session, by date (1 = first).")
    name: str
    starts_on: date
    ends_on: date
    is_current: bool


class SessionResponse(ApiModel):
    id: UUID
    name: str
    starts_on: date
    ends_on: date
    is_current: bool
    terms: list[TermResponse]


class CreateClassRequest(ApiModel):
    name: str = Field(min_length=1, max_length=120)
    code: str = Field(min_length=1, max_length=32)
    grade_level: LevelCode
    capacity: int | None = Field(default=None, ge=1, le=1000)
    class_teacher_id: UUID | None = None


class UpdateClassRequest(ApiModel):
    """Partial update. Send ``class_teacher_id: null`` to remove the class teacher."""

    name: str | None = Field(default=None, min_length=1, max_length=120)
    capacity: int | None = Field(default=None, ge=1, le=1000)
    class_teacher_id: UUID | None = None
    active: bool | None = None


class ClassResponse(ApiModel):
    id: UUID
    name: str
    code: str
    grade_level: str
    class_teacher_id: UUID | None
    capacity: int | None
    active: bool
    subject_ids: list[UUID]


class CreateSubjectRequest(ApiModel):
    name: str = Field(min_length=1, max_length=120)
    code: str = Field(min_length=1, max_length=32)
    grade_level: LevelCode
    description: str = Field(default="", max_length=2000)
    elective: bool = Field(
        default=False,
        description="true: only students who choose it take it (directly or by combination).",
    )


class UpdateSubjectRequest(ApiModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    elective: bool | None = None


class SubjectResponse(ApiModel):
    id: UUID
    name: str
    code: str
    grade_level: str
    description: str
    active: bool
    elective: bool


class LinkSubjectRequest(ApiModel):
    teacher_id: UUID | None = None


class EnrolRequest(ApiModel):
    student_id: UUID
    class_id: UUID


class EnrolmentResponse(ApiModel):
    id: UUID
    student_id: UUID
    class_id: UUID
    session_id: UUID
    status: str
    enrolled_at: datetime
