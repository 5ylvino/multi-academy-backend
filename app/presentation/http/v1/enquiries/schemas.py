"""Enquiry requests and responses."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field

from app.presentation.http.v1.schemas import ApiModel, PageMeta


class SubmitEnquiryRequest(ApiModel):
    kind: Literal["demo", "contact"] = "demo"
    name: str = Field(min_length=1, max_length=120)
    email: str = Field(min_length=3, max_length=254)
    phone: str = Field(default="", max_length=32)
    organization: str = Field(min_length=1, max_length=160, description="The school's name.")
    message: str = Field(default="", max_length=2000)
    #: Hidden from people by the form; bots fill it in.
    website: str = Field(default="", max_length=200)


class SubmitEnquiryResponse(ApiModel):
    reference: str
    message: str


class EnquiryResponse(ApiModel):
    id: UUID
    reference: str
    kind: str
    name: str
    email: str
    phone: str
    organization: str
    message: str
    status: str
    note: str
    created_at: datetime
    updated_at: datetime
    updated_by: UUID | None


class EnquiryPage(ApiModel):
    items: list[EnquiryResponse]
    page: PageMeta


class EnquiryCountsResponse(ApiModel):
    new: int
    contacted: int
    closed: int


class UpdateEnquiryRequest(ApiModel):
    status: Literal["new", "contacted", "closed"] | None = None
    note: str | None = Field(default=None, max_length=2000)
