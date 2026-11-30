from __future__ import annotations

import base64
import json
from datetime import date, timedelta
from uuid import UUID

from sqlalchemy import func, or_, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.library.catalogue import Book, Copy, CopyStatus
from app.domain.library.loans import LendingRules, Loan, LoanStatus
from app.domain.shared.errors import Conflict, ValidationFailed
from app.domain.shared.value_objects import Page
from app.infrastructure.persistence.models.library import (
    LibraryBookRow,
    LibraryCopyRow,
    LibraryLoanRow,
    LibrarySettingsRow,
)
from app.infrastructure.persistence.repositories.scope_state import ScopeState

REMIND_EVERY = timedelta(days=7)


def _encode(parts: list[str]) -> str:
    return base64.urlsafe_b64encode(json.dumps(parts).encode()).decode().rstrip("=")


def _decode(cursor: str, size: int) -> list[str]:
    try:
        parts = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
        if (
            isinstance(parts, list)
            and len(parts) == size
            and all(isinstance(p, str) for p in parts)
        ):
            return parts
    except (ValueError, TypeError):
        pass
    raise ValidationFailed("Cursor is not valid.", details={"field": "cursor"})


def _like(text: str) -> str:
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _book(r: LibraryBookRow) -> Book:
    return Book(
        id=r.id,
        tenant_id=r.tenant_id,
        title=r.title,
        authors=r.authors,
        isbn=r.isbn,
        publisher=r.publisher,
        year=r.year,
        category=r.category,
        school_level=r.school_level,
        shelf=r.shelf,
        created_at=r.created_at,
        updated_at=r.updated_at,
        active=r.active,
    )


def _book_values(b: Book) -> dict[str, object]:
    return {
        "title": b.title,
        "authors": b.authors,
        "isbn": b.isbn,
        "publisher": b.publisher,
        "year": b.year,
        "category": b.category,
        "school_level": b.school_level,
        "shelf": b.shelf,
        "updated_at": b.updated_at,
        "active": b.active,
    }


def _copy(r: LibraryCopyRow) -> Copy:
    return Copy(
        id=r.id,
        tenant_id=r.tenant_id,
        book_id=r.book_id,
        accession=r.accession,
        status=CopyStatus(r.status),
        note=r.note,
        added_at=r.added_at,
    )


def _loan(r: LibraryLoanRow) -> Loan:
    return Loan(
        id=r.id,
        tenant_id=r.tenant_id,
        copy_id=r.copy_id,
        book_id=r.book_id,
        borrower_id=r.borrower_id,
        issued_by=r.issued_by,
        issued_at=r.issued_at,
        due_on=r.due_on,
        status=LoanStatus(r.status),
        renewals=r.renewals,
        returned_at=r.returned_at,
        closed_by=r.closed_by,
        reminded_on=r.reminded_on,
    )


def _loan_values(n: Loan) -> dict[str, object]:
    return {
        "due_on": n.due_on,
        "status": n.status.value,
        "renewals": n.renewals,
        "returned_at": n.returned_at,
        "closed_by": n.closed_by,
        "reminded_on": n.reminded_on,
    }


class SqlLibraryRepository:
    def __init__(self, session: AsyncSession, scope: ScopeState) -> None:
        self._s = session
        self._scope = scope

    @property
    def _tid(self) -> UUID:
        if self._scope.tenant_id is None:
            raise RuntimeError("The library needs a tenant scope.")
        return self._scope.tenant_id

    # ---- rules ---------------------------------------------------------------------------------

    async def rules(self) -> LendingRules:
        row = await self._s.get(LibrarySettingsRow, self._tid)
        if row is None:
            return LendingRules()
        return LendingRules(
            loan_days=row.loan_days, student_limit=row.student_limit, staff_limit=row.staff_limit
        )

    async def save_rules(self, rules: LendingRules) -> None:
        values = {
            "loan_days": rules.loan_days,
            "student_limit": rules.student_limit,
            "staff_limit": rules.staff_limit,
        }
        await self._s.execute(
            insert(LibrarySettingsRow)
            .values(tenant_id=self._tid, **values)
            .on_conflict_do_update(index_elements=["tenant_id"], set_=values)
        )

    async def next_accession(self) -> int:
        t = LibrarySettingsRow.__table__
        value = await self._s.scalar(
            insert(LibrarySettingsRow)
            .values(tenant_id=self._tid, next_accession=2)
            .on_conflict_do_update(
                index_elements=["tenant_id"], set_={"next_accession": t.c.next_accession + 1}
            )
            .returning(LibrarySettingsRow.next_accession)
        )
        return int(value or 2) - 1

    # ---- catalogue -----------------------------------------------------------------------------

    async def add_book(self, book: Book) -> None:
        self._s.add(
            LibraryBookRow(
                tenant_id=self._tid, id=book.id, created_at=book.created_at, **_book_values(book)
            )
        )
        await self._s.flush()

    async def get_book(self, book_id: UUID, *, for_update: bool = False) -> Book | None:
        stmt = select(LibraryBookRow).where(
            LibraryBookRow.tenant_id == self._tid, LibraryBookRow.id == book_id
        )
        if for_update:
            stmt = stmt.with_for_update()
        row = await self._s.scalar(stmt)
        return _book(row) if row else None

    async def save_book(self, book: Book) -> None:
        await self._s.execute(
            update(LibraryBookRow)
            .where(LibraryBookRow.tenant_id == self._tid, LibraryBookRow.id == book.id)
            .values(**_book_values(book))
        )

    async def search(
        self,
        *,
        q: str | None,
        category: str | None,
        level: str | None,
        cursor: str | None,
        limit: int,
    ) -> Page[Book]:
        b = LibraryBookRow
        title = func.lower(b.title)
        stmt = select(b).where(b.tenant_id == self._tid, b.active.is_(True))
        if q and q.strip():
            text = q.strip()
            digits = text.replace("-", "").replace(" ", "")
            accession = select(LibraryCopyRow.book_id).where(
                LibraryCopyRow.tenant_id == self._tid, LibraryCopyRow.accession == text.upper()
            )
            stmt = stmt.where(
                or_(
                    b.title.ilike(_like(text), escape="\\"),
                    b.authors.ilike(_like(text), escape="\\"),
                    b.isbn == digits.upper(),
                    b.id.in_(accession),
                )
            )
        if category:
            stmt = stmt.where(func.lower(b.category) == category.strip().lower())
        if level:
            stmt = stmt.where(b.school_level == level)
        if cursor:
            after_title, after_id = _decode(cursor, 2)
            stmt = stmt.where(tuple_(title, b.id) > tuple_(after_title, UUID(after_id)))
        rows = list(await self._s.scalars(stmt.order_by(title, b.id).limit(limit + 1)))
        more = len(rows) > limit
        rows = rows[:limit]
        return Page(
            items=[_book(r) for r in rows],
            next_cursor=_encode([rows[-1].title.lower(), str(rows[-1].id)])
            if more and rows
            else None,
        )

    async def copy_counts(self, book_ids: list[UUID]) -> dict[UUID, tuple[int, int]]:
        if not book_ids:
            return {}
        c = LibraryCopyRow
        rows = await self._s.execute(
            select(
                c.book_id,
                func.count(),
                func.count().filter(c.status == CopyStatus.AVAILABLE.value),
            )
            .where(
                c.tenant_id == self._tid,
                c.book_id.in_(book_ids),
                c.status.in_([CopyStatus.AVAILABLE.value, CopyStatus.ON_LOAN.value]),
            )
            .group_by(c.book_id)
        )
        return {r[0]: (int(r[1]), int(r[2])) for r in rows.all()}

    async def add_copies(self, copies: list[Copy]) -> None:
        for c in copies:
            self._s.add(
                LibraryCopyRow(
                    tenant_id=self._tid,
                    id=c.id,
                    book_id=c.book_id,
                    accession=c.accession,
                    status=c.status.value,
                    note=c.note,
                    added_at=c.added_at,
                )
            )
        try:
            await self._s.flush()
        except IntegrityError as exc:
            raise Conflict(
                "One of these accession numbers is already used.", code="accession_taken"
            ) from exc

    async def copies_of(self, book_id: UUID) -> list[Copy]:
        rows = await self._s.scalars(
            select(LibraryCopyRow)
            .where(LibraryCopyRow.tenant_id == self._tid, LibraryCopyRow.book_id == book_id)
            .order_by(LibraryCopyRow.accession)
        )
        return [_copy(r) for r in rows]

    async def get_copy(self, copy_id: UUID, *, for_update: bool = False) -> Copy | None:
        stmt = select(LibraryCopyRow).where(
            LibraryCopyRow.tenant_id == self._tid, LibraryCopyRow.id == copy_id
        )
        if for_update:
            stmt = stmt.with_for_update()
        row = await self._s.scalar(stmt)
        return _copy(row) if row else None

    async def copy_by_accession(self, accession: str, *, for_update: bool = False) -> Copy | None:
        stmt = select(LibraryCopyRow).where(
            LibraryCopyRow.tenant_id == self._tid,
            LibraryCopyRow.accession == accession.strip().upper(),
        )
        if for_update:
            stmt = stmt.with_for_update()
        row = await self._s.scalar(stmt)
        return _copy(row) if row else None

    async def save_copy(self, copy: Copy) -> None:
        await self._s.execute(
            update(LibraryCopyRow)
            .where(LibraryCopyRow.tenant_id == self._tid, LibraryCopyRow.id == copy.id)
            .values(status=copy.status.value, note=copy.note)
        )

    # ---- loans ---------------------------------------------------------------------------------

    async def add_loan(self, loan: Loan) -> None:
        self._s.add(
            LibraryLoanRow(
                tenant_id=self._tid,
                id=loan.id,
                copy_id=loan.copy_id,
                book_id=loan.book_id,
                borrower_id=loan.borrower_id,
                issued_by=loan.issued_by,
                issued_at=loan.issued_at,
                **_loan_values(loan),
            )
        )
        try:
            await self._s.flush()
        except IntegrityError as exc:
            raise Conflict("This copy is already out on loan.", code="copy_unavailable") from exc

    async def get_loan(self, loan_id: UUID, *, for_update: bool = False) -> Loan | None:
        stmt = select(LibraryLoanRow).where(
            LibraryLoanRow.tenant_id == self._tid, LibraryLoanRow.id == loan_id
        )
        if for_update:
            stmt = stmt.with_for_update()
        row = await self._s.scalar(stmt)
        return _loan(row) if row else None

    async def open_loan_of(self, copy_id: UUID, *, for_update: bool = False) -> Loan | None:
        stmt = select(LibraryLoanRow).where(
            LibraryLoanRow.tenant_id == self._tid,
            LibraryLoanRow.copy_id == copy_id,
            LibraryLoanRow.status == LoanStatus.OPEN.value,
        )
        if for_update:
            stmt = stmt.with_for_update()
        row = await self._s.scalar(stmt)
        return _loan(row) if row else None

    async def save_loan(self, loan: Loan) -> None:
        await self._s.execute(
            update(LibraryLoanRow)
            .where(LibraryLoanRow.tenant_id == self._tid, LibraryLoanRow.id == loan.id)
            .values(**_loan_values(loan))
        )

    async def borrower_load(self, borrower_id: UUID, today: date) -> tuple[int, int]:
        n = LibraryLoanRow
        row = (
            await self._s.execute(
                select(func.count(), func.count().filter(n.due_on < today)).where(
                    n.tenant_id == self._tid,
                    n.borrower_id == borrower_id,
                    n.status == LoanStatus.OPEN.value,
                )
            )
        ).one()
        return int(row[0]), int(row[1])

    async def loans(
        self,
        *,
        borrower_ids: set[UUID] | None,
        status: LoanStatus | None,
        overdue_on: date | None,
        cursor: str | None,
        limit: int,
    ) -> Page[Loan]:
        n = LibraryLoanRow
        stmt = select(n).where(n.tenant_id == self._tid)
        if borrower_ids is not None:
            if not borrower_ids:
                return Page(items=[], next_cursor=None)
            stmt = stmt.where(n.borrower_id.in_(sorted(borrower_ids)))
        if overdue_on is not None:
            stmt = stmt.where(n.status == LoanStatus.OPEN.value, n.due_on < overdue_on)
        elif status is not None:
            stmt = stmt.where(n.status == status.value)
        if cursor:
            (after,) = _decode(cursor, 1)
            stmt = stmt.where(n.id < UUID(after))
        rows = list(await self._s.scalars(stmt.order_by(n.id.desc()).limit(limit + 1)))
        more = len(rows) > limit
        rows = rows[:limit]
        return Page(
            items=[_loan(r) for r in rows],
            next_cursor=_encode([str(rows[-1].id)]) if more and rows else None,
        )

    async def due_for_reminder(self, today: date, limit: int) -> list[Loan]:
        n = LibraryLoanRow
        stmt = select(n).where(
            n.status == LoanStatus.OPEN.value,
            n.due_on < today,
            or_(n.reminded_on.is_(None), n.reminded_on <= today - REMIND_EVERY),
        )
        if self._scope.tenant_id is not None:
            stmt = stmt.where(n.tenant_id == self._scope.tenant_id)
        rows = await self._s.scalars(stmt.order_by(n.due_on).limit(limit))
        return [_loan(r) for r in rows]
