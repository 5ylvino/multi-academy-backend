"""PDF documents (report cards, fee statements, receipts) and the school letterhead.

Asking for a PDF returns 202 with the document's id; the worker makes the file in the background,
usually within seconds. Poll ``GET /documents/{id}`` until ``status`` is ``ready`` and then
download ``/documents/{id}/file``.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, File, Response, UploadFile, status
from pydantic import Field

from app.domain.documents.document import MAX_CREST_BYTES
from app.domain.shared.errors import ValidationFailed
from app.presentation.http.dependencies.auth import SchoolPrincipal
from app.presentation.http.dependencies.context import UseCasesDep
from app.presentation.http.v1.schemas import ApiModel
from app.use_cases.documents.letterhead import UpdateLetterhead

router = APIRouter(tags=["documents"])
_ACCEPTED = status.HTTP_202_ACCEPTED


class DocumentResponse(ApiModel):
    id: UUID
    kind: str
    status: str
    filename: str
    size_bytes: int | None
    created_at: datetime
    ready_at: datetime | None
    expires_at: datetime
    failure: str | None


class ReportCardDocumentRequest(ApiModel):
    term_id: UUID
    student_id: UUID


class StatementDocumentRequest(ApiModel):
    student_id: UUID


class ReceiptDocumentRequest(ApiModel):
    payment_id: UUID


class LetterheadRequest(ApiModel):
    address: str | None = Field(default=None, max_length=300)
    phone: str | None = Field(default=None, max_length=60)
    email: str | None = Field(default=None, max_length=254)
    website: str | None = Field(default=None, max_length=200)
    motto: str | None = Field(default=None, max_length=160)


class LetterheadResponse(ApiModel):
    school_name: str
    address: str | None
    phone: str | None
    email: str | None
    website: str | None
    motto: str | None
    has_crest: bool
    updated_at: datetime | None


@router.post(
    "/documents/report-cards", response_model=DocumentResponse, status_code=status.HTTP_202_ACCEPTED
)
async def request_report_card(
    body: ReportCardDocumentRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> DocumentResponse:
    view = await uc.documents.report_card(
        principal, term_id=body.term_id, student_id=body.student_id
    )
    return DocumentResponse.model_validate(view)


@router.post(
    "/documents/fee-statements",
    response_model=DocumentResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def request_fee_statement(
    body: StatementDocumentRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> DocumentResponse:
    view = await uc.documents.fee_statement(principal, student_id=body.student_id)
    return DocumentResponse.model_validate(view)


@router.post(
    "/documents/receipts", response_model=DocumentResponse, status_code=status.HTTP_202_ACCEPTED
)
async def request_receipt(
    body: ReceiptDocumentRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> DocumentResponse:
    view = await uc.documents.receipt(principal, payment_id=body.payment_id)
    return DocumentResponse.model_validate(view)


@router.get("/documents/{document_id}", response_model=DocumentResponse)
async def get_document(
    document_id: UUID, principal: SchoolPrincipal, uc: UseCasesDep
) -> DocumentResponse:
    return DocumentResponse.model_validate(await uc.documents.get(principal, document_id))


@router.get("/documents/{document_id}/file", response_class=Response)
async def download_document(
    document_id: UUID, principal: SchoolPrincipal, uc: UseCasesDep
) -> Response:
    """409 ``document_not_ready`` until the worker has made it."""
    file = await uc.documents.file(principal, document_id)
    return Response(
        content=file.content,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{file.filename}"',
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


# ---- letterhead ---------------------------------------------------------------------------------


@router.get("/letterhead", response_model=LetterheadResponse)
async def get_letterhead(principal: SchoolPrincipal, uc: UseCasesDep) -> LetterheadResponse:
    return LetterheadResponse.model_validate(await uc.letterheads.get(principal))


@router.put("/letterhead", response_model=LetterheadResponse)
async def update_letterhead(
    body: LetterheadRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> LetterheadResponse:
    view = await uc.letterheads.update(
        principal,
        UpdateLetterhead(
            address=body.address,
            phone=body.phone,
            email=body.email,
            website=body.website,
            motto=body.motto,
        ),
    )
    return LetterheadResponse.model_validate(view)


@router.put("/letterhead/crest", response_model=LetterheadResponse)
async def upload_crest(
    principal: SchoolPrincipal,
    uc: UseCasesDep,
    file: Annotated[UploadFile, File(description="PNG or JPEG, up to 1 MB")],
) -> LetterheadResponse:
    data = await file.read(MAX_CREST_BYTES + 1)
    if len(data) > MAX_CREST_BYTES:
        raise ValidationFailed("Upload an image of up to 1 MB.", details={"field": "file"})
    return LetterheadResponse.model_validate(await uc.letterheads.set_crest(principal, data))


@router.delete("/letterhead/crest", response_model=LetterheadResponse)
async def remove_crest(principal: SchoolPrincipal, uc: UseCasesDep) -> LetterheadResponse:
    return LetterheadResponse.model_validate(await uc.letterheads.remove_crest(principal))


@router.get("/letterhead/crest", response_class=Response)
async def get_crest(principal: SchoolPrincipal, uc: UseCasesDep) -> Response:
    crest = await uc.letterheads.crest(principal)
    return Response(
        content=crest.content,
        media_type=crest.content_type,
        headers={"Cache-Control": "private, max-age=300", "X-Content-Type-Options": "nosniff"},
    )
