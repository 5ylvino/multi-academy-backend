"""The school library: catalogue, copies, lending and each borrower's loans.

Librarians work by scanning a copy's accession code: ``POST /library/loans`` to lend it,
``POST /library/returns`` to take it back.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Query
from pydantic import Field

from app.domain.library.loans import LoanStatus
from app.presentation.http.dependencies.auth import SchoolPrincipal
from app.presentation.http.dependencies.context import UseCasesDep
from app.presentation.http.v1.schemas import ApiModel
from app.use_cases.library.service import BookInput

router = APIRouter(prefix="/library", tags=["library"])

Accession = Annotated[str, Field(min_length=1, max_length=32)]
Level = Literal["nursery", "primary", "secondary"]


class RulesModel(ApiModel):
    loan_days: int = Field(ge=1, le=90)
    student_limit: int = Field(ge=1, le=20)
    staff_limit: int = Field(ge=1, le=20)


class BookBody(ApiModel):
    title: str = Field(min_length=1, max_length=300)
    authors: str | None = Field(default=None, max_length=300)
    isbn: str | None = Field(default=None, max_length=20)
    publisher: str | None = Field(default=None, max_length=200)
    year: int | None = None
    category: str | None = Field(default=None, max_length=60, examples=["Fiction"])
    school_level: Level | None = None
    shelf: str | None = Field(default=None, max_length=40, examples=["F-3"])

    def to_input(self) -> BookInput:
        return BookInput(**self.model_dump(exclude={"copies", "accessions"}))


class NewBookRequest(BookBody):
    copies: int = Field(default=0, ge=0, le=200, description="Copies with automatic codes")
    accessions: list[Accession] = Field(
        default_factory=list, max_length=200, description="Or your own barcodes"
    )


class CopiesRequest(ApiModel):
    count: int = Field(default=0, ge=0, le=200)
    accessions: list[Accession] = Field(default_factory=list, max_length=200)


class WithdrawRequest(ApiModel):
    reason: str = Field(min_length=1, max_length=300, examples=["Damaged beyond repair"])


class CopyModel(ApiModel):
    id: UUID
    accession: str
    status: str
    note: str | None
    due_on: date | None
    borrower_id: UUID | None
    borrower_name: str | None


class BookResponse(ApiModel):
    id: UUID
    title: str
    authors: str | None
    isbn: str | None
    publisher: str | None
    year: int | None
    category: str | None
    school_level: str | None
    shelf: str | None
    active: bool
    copies: int
    available: int
    copy_list: list[CopyModel] | None


class BookPage(ApiModel):
    items: list[BookResponse]
    next_cursor: str | None


class LendRequest(ApiModel):
    accession: Accession
    borrower_id: UUID
    due_on: date | None = Field(default=None, description="Default: the school's loan period")


class ReturnRequest(ApiModel):
    accession: Accession


class LoanResponse(ApiModel):
    id: UUID
    book_id: UUID
    title: str
    copy_id: UUID
    accession: str
    borrower_id: UUID
    borrower_name: str | None
    issued_at: datetime
    due_on: date
    overdue: bool
    renewals: int
    status: str
    returned_at: datetime | None


class LoanPage(ApiModel):
    items: list[LoanResponse]
    next_cursor: str | None


@router.get("/rules", response_model=RulesModel)
async def get_rules(principal: SchoolPrincipal, uc: UseCasesDep) -> RulesModel:
    return RulesModel.model_validate(await uc.library.rules(principal))


@router.put("/rules", response_model=RulesModel)
async def set_rules(body: RulesModel, principal: SchoolPrincipal, uc: UseCasesDep) -> RulesModel:
    view = await uc.library.set_rules(principal, **body.model_dump())
    return RulesModel.model_validate(view)


@router.post("/books", response_model=BookResponse, status_code=201)
async def add_book(
    body: NewBookRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> BookResponse:
    view = await uc.library.add_book(
        principal, body.to_input(), copies=body.copies, accessions=body.accessions
    )
    return BookResponse.model_validate(view)


@router.get("/books", response_model=BookPage)
async def search_books(
    principal: SchoolPrincipal,
    uc: UseCasesDep,
    q: Annotated[
        str | None, Query(max_length=200, description="Title, author, ISBN or code")
    ] = None,
    category: Annotated[str | None, Query(max_length=60)] = None,
    level: Annotated[Level | None, Query()] = None,
    cursor: Annotated[str | None, Query(max_length=400)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> BookPage:
    page = await uc.library.search(
        principal, q=q, category=category, level=level, cursor=cursor, limit=limit
    )
    return BookPage(
        items=[BookResponse.model_validate(b) for b in page.items], next_cursor=page.next_cursor
    )


@router.get("/books/{book_id}", response_model=BookResponse)
async def get_book(book_id: UUID, principal: SchoolPrincipal, uc: UseCasesDep) -> BookResponse:
    return BookResponse.model_validate(await uc.library.get_book(principal, book_id))


@router.put("/books/{book_id}", response_model=BookResponse)
async def update_book(
    book_id: UUID, body: BookBody, principal: SchoolPrincipal, uc: UseCasesDep
) -> BookResponse:
    view = await uc.library.update_book(principal, book_id, body.to_input())
    return BookResponse.model_validate(view)


@router.post("/books/{book_id}/retire", response_model=BookResponse)
async def retire_book(book_id: UUID, principal: SchoolPrincipal, uc: UseCasesDep) -> BookResponse:
    return BookResponse.model_validate(await uc.library.retire_book(principal, book_id))


@router.post("/books/{book_id}/copies", response_model=BookResponse)
async def add_copies(
    book_id: UUID, body: CopiesRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> BookResponse:
    view = await uc.library.add_copies(
        principal, book_id, count=body.count, accessions=body.accessions
    )
    return BookResponse.model_validate(view)


@router.post("/copies/{copy_id}/withdraw", response_model=CopyModel)
async def withdraw_copy(
    copy_id: UUID, body: WithdrawRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> CopyModel:
    return CopyModel.model_validate(await uc.library.withdraw_copy(principal, copy_id, body.reason))


@router.post("/loans", response_model=LoanResponse, status_code=201)
async def lend(body: LendRequest, principal: SchoolPrincipal, uc: UseCasesDep) -> LoanResponse:
    """Refused while the borrower has an overdue book or holds the most allowed."""
    view = await uc.library.issue(
        principal, accession=body.accession, borrower_id=body.borrower_id, due_on=body.due_on
    )
    return LoanResponse.model_validate(view)


@router.post("/returns", response_model=LoanResponse)
async def take_back(
    body: ReturnRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> LoanResponse:
    return LoanResponse.model_validate(
        await uc.library.take_back(principal, accession=body.accession)
    )


@router.get("/loans", response_model=LoanPage)
async def list_loans(
    principal: SchoolPrincipal,
    uc: UseCasesDep,
    borrower_id: Annotated[UUID | None, Query()] = None,
    status: Annotated[Literal["open", "returned", "lost"] | None, Query()] = None,
    overdue: Annotated[bool, Query(description="Only open loans past their due date")] = False,
    cursor: Annotated[str | None, Query(max_length=400)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> LoanPage:
    page = await uc.library.loans(
        principal,
        borrower_id=borrower_id,
        status=LoanStatus(status) if status else None,
        overdue=overdue,
        cursor=cursor,
        limit=limit,
    )
    return LoanPage(
        items=[LoanResponse.model_validate(v) for v in page.items], next_cursor=page.next_cursor
    )


@router.get("/my-loans", response_model=list[LoanResponse])
async def my_loans(
    principal: SchoolPrincipal,
    uc: UseCasesDep,
    student_id: Annotated[UUID | None, Query(description="A parent's child")] = None,
) -> list[LoanResponse]:
    views = await uc.library.my_loans(principal, student_id=student_id)
    return [LoanResponse.model_validate(v) for v in views]


@router.post("/loans/{loan_id}/renew", response_model=LoanResponse)
async def renew(loan_id: UUID, principal: SchoolPrincipal, uc: UseCasesDep) -> LoanResponse:
    """Librarians renew any loan; borrowers their own, twice, while it isn't overdue."""
    return LoanResponse.model_validate(await uc.library.renew(principal, loan_id))


@router.post("/loans/{loan_id}/lost", response_model=LoanResponse)
async def mark_lost(loan_id: UUID, principal: SchoolPrincipal, uc: UseCasesDep) -> LoanResponse:
    return LoanResponse.model_validate(await uc.library.mark_lost(principal, loan_id))
