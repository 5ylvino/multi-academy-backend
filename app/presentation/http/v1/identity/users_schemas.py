"""School staff and student account models."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import EmailStr, Field

from app.presentation.http.v1.schemas import ApiModel, PageMeta


class InviteUserRequest(ApiModel):
    email: EmailStr
    full_name: str = Field(min_length=2, max_length=160)
    roles: list[str] = Field(min_length=1, max_length=8)
    capabilities: list[str] = Field(default_factory=list, max_length=64)
    section_ids: list[UUID] | None = Field(
        default=None,
        max_length=3,
        description="Sections a head, teacher or section staff member works in. Required for "
        "heads and teachers when the school has more than one section.",
    )


class AcceptInviteRequest(ApiModel):
    token: str = Field(min_length=16, max_length=256)
    password: str = Field(min_length=10, max_length=128)


class InvitePreviewRequest(ApiModel):
    token: str = Field(min_length=16, max_length=256)


class InvitePreviewResponse(ApiModel):
    school_name: str
    full_name: str
    roles: list[str]
    state: str = Field(description="pending, used (sign in instead) or expired (ask for a new one)")


class SchoolUserResponse(ApiModel):
    id: UUID
    email: str | None
    full_name: str
    roles: list[str]
    capabilities: list[str]
    status: str
    last_login_at: datetime | None
    created_at: datetime


class SchoolUserPage(ApiModel):
    items: list[SchoolUserResponse]
    page: PageMeta


class SchoolUserLookupResponse(ApiModel):
    id: UUID
    full_name: str
    roles: list[str]
    status: str


class SchoolUserLookupList(ApiModel):
    items: list[SchoolUserLookupResponse]


class UpdateUserRequest(ApiModel):
    """Only the fields sent change."""

    full_name: str | None = Field(default=None, min_length=2, max_length=160)
    roles: list[str] | None = Field(default=None, min_length=1, max_length=8)
    capabilities: list[str] | None = Field(default=None, max_length=64)
    section_ids: list[UUID] | None = Field(default=None, max_length=3)


class DeactivateUserRequest(ApiModel):
    reason: str = Field(default="", max_length=300, description="Why, for the activity log")
