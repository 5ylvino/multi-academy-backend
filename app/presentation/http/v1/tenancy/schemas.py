"""Tenancy request and response models."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import EmailStr, Field

from app.presentation.http.v1.schemas import ApiModel, PageMeta

LevelCode = Annotated[str, Field(min_length=1, max_length=16, pattern=r"^[a-z0-9][a-z0-9_-]*$")]


class SectionPlanRequest(ApiModel):
    name: str = Field(min_length=1, max_length=60)
    levels: list[LevelCode] = Field(min_length=1, max_length=30)


class RegisterSchoolRequest(ApiModel):
    school_name: str = Field(min_length=2, max_length=160)
    slug: str | None = Field(default=None, min_length=3, max_length=63)
    structure: Literal["nigeria", "british", "american"] = Field(
        default="nigeria",
        description="The level list to start from. nigeria: Creche, Nursery 1-2, Primary 1-6, "
        "JSS 1-3, SS 1-3 (sections 'Nursery and Primary' and 'Secondary'). british: Nursery, "
        "Reception, Years 1-13. american: Pre-K, Kindergarten, Grades 1-12. Levels can be "
        "added, renamed and re-ordered later.",
    )
    levels: list[LevelCode] | None = Field(
        default=None,
        max_length=30,
        description="The levels of that list the school teaches, e.g. only p1-p6 for a primary "
        "school. All of them when left out.",
        examples=[["p1", "p2", "p3", "p4", "p5", "p6"]],
    )
    sections: list[SectionPlanRequest] | None = Field(
        default=None,
        max_length=10,
        description="An explicit grouping of the levels into sections; overrides the "
        "structure's grouping. Every level taught must be in exactly one section.",
    )
    per_section_roles: list[
        Literal["bursar", "nurse", "guard", "driver", "administrative_staff"]
    ] = Field(
        default_factory=list,
        max_length=5,
        description="Service roles that work per section. Those not listed serve the whole school.",
    )
    country_code: str = Field(default="NG", min_length=2, max_length=2)
    timezone: str | None = Field(default=None, max_length=64, examples=["Africa/Lagos"])
    admin_full_name: str = Field(min_length=2, max_length=160)
    admin_email: EmailStr
    admin_password: str = Field(min_length=10, max_length=128)


class RegisterSchoolResponse(ApiModel):
    tenant_id: UUID
    slug: str
    status: str
    verification_expires_in: int


class VerifySchoolRequest(ApiModel):
    email: EmailStr
    code: str = Field(pattern=r"^\d{6}$")


class ResendVerificationRequest(ApiModel):
    email: EmailStr


class BootstrapLevelResponse(ApiModel):
    code: str
    name: str
    stage: str
    section_id: UUID


class BootstrapSectionResponse(ApiModel):
    id: UUID
    name: str
    levels: list[str]
    features: list[str]


class BootstrapResponse(ApiModel):
    tenant_id: UUID
    school_name: str
    slug: str
    status: str
    plan_code: str
    grade_levels: list[BootstrapLevelResponse] = Field(
        description="The school's levels in order (youngest first)."
    )
    timezone: str
    config_version: int
    features: dict[str, bool]
    user_id: UUID
    roles: list[str]
    permissions: list[str]
    sections: list[BootstrapSectionResponse] = Field(
        description="The school's sections, each with its levels and the features it uses."
    )
    whole_school: bool = Field(description="True when this person covers every section.")
    my_section_ids: list[UUID] = Field(description="The sections to show this person.")


class TenantResponse(ApiModel):
    id: UUID
    slug: str
    name: str
    status: str
    status_reason: str | None
    plan_code: str
    country_code: str
    contact_email: str
    created_at: datetime
    trial_ends_at: datetime | None
    config_version: int


class TenantPage(ApiModel):
    items: list[TenantResponse]
    page: PageMeta


class ChangeTenantStatusRequest(ApiModel):
    action: Literal["suspend", "reinstate", "activate"]
    reason: str | None = Field(default=None, max_length=500)
