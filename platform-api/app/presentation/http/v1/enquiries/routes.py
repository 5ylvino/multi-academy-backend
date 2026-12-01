"""Demo and contact requests: the public website form, and the owner console's inbox."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, status

from app.presentation.http.dependencies.auth import PlatformPrincipal
from app.presentation.http.dependencies.context import ClientInfoDep, UseCasesDep
from app.presentation.http.v1.enquiries.schemas import (
    EnquiryCountsResponse,
    EnquiryPage,
    EnquiryResponse,
    SubmitEnquiryRequest,
    SubmitEnquiryResponse,
    UpdateEnquiryRequest,
)
from app.presentation.http.v1.schemas import PageMeta
from app.use_cases.enquiries.enquiries import SubmitEnquiryCommand, UpdateEnquiryCommand

public_router = APIRouter(tags=["enquiries"])
platform_router = APIRouter(prefix="/platform/enquiries", tags=["platform enquiries"])


@public_router.post(
    "/enquiries", response_model=SubmitEnquiryResponse, status_code=status.HTTP_201_CREATED
)
async def submit_enquiry(
    body: SubmitEnquiryRequest, uc: UseCasesDep, client: ClientInfoDep
) -> SubmitEnquiryResponse:
    """Book a demo or send a message from the public website. No account needed."""
    result = await uc.submit_enquiry(
        SubmitEnquiryCommand(
            kind=body.kind,
            name=body.name,
            email=body.email,
            phone=body.phone,
            organization=body.organization,
            message=body.message,
            honeypot=body.website,
            client_ip=client.ip_address,
        )
    )
    return SubmitEnquiryResponse(
        reference=result.reference, message="Thank you. We will be in touch shortly."
    )


@platform_router.get("", response_model=EnquiryPage)
async def list_enquiries(
    principal: PlatformPrincipal,
    uc: UseCasesDep,
    status_filter: Annotated[str | None, Query(alias="status", max_length=16)] = None,
    kind: Annotated[str | None, Query(max_length=16)] = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
    cursor: Annotated[str | None, Query(max_length=64)] = None,
    limit: Annotated[int | None, Query(ge=1, le=200)] = None,
) -> EnquiryPage:
    page = await uc.list_enquiries(
        principal, status=status_filter, kind=kind, search=q, cursor=cursor, limit=limit
    )
    return EnquiryPage(
        items=[EnquiryResponse.model_validate(e) for e in page.items],
        page=PageMeta(next_cursor=page.next_cursor),
    )


@platform_router.get("/counts", response_model=EnquiryCountsResponse)
async def enquiry_counts(principal: PlatformPrincipal, uc: UseCasesDep) -> EnquiryCountsResponse:
    return EnquiryCountsResponse.model_validate(await uc.enquiry_counts(principal))


@platform_router.get("/{enquiry_id}", response_model=EnquiryResponse)
async def get_enquiry(
    enquiry_id: UUID, principal: PlatformPrincipal, uc: UseCasesDep
) -> EnquiryResponse:
    return EnquiryResponse.model_validate(await uc.get_enquiry(principal, enquiry_id))


@platform_router.patch("/{enquiry_id}", response_model=EnquiryResponse)
async def update_enquiry(
    enquiry_id: UUID, body: UpdateEnquiryRequest, principal: PlatformPrincipal, uc: UseCasesDep
) -> EnquiryResponse:
    view = await uc.update_enquiry(
        principal, UpdateEnquiryCommand(enquiry_id=enquiry_id, status=body.status, note=body.note)
    )
    return EnquiryResponse.model_validate(view)
