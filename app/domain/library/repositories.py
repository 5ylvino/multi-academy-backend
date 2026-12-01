from __future__ import annotations

from datetime import date
from typing import Protocol
from uuid import UUID

from app.domain.library.catalogue import Book, Copy
from app.domain.library.loans import LendingRules, Loan, LoanStatus
from app.domain.shared.value_objects import Page


class LibraryRepository(Protocol):
    async def rules(self) -> LendingRules: ...

    async def save_rules(self, rules: LendingRules) -> None: ...

    async def next_accession(self) -> int:
        """Reserve the next number for an automatic accession code (locks the counter)."""
        ...

    async def add_book(self, book: Book) -> None: ...

    async def get_book(self, book_id: UUID, *, for_update: bool = False) -> Book | None: ...

    async def save_book(self, book: Book) -> None: ...

    async def search(
        self,
        *,
        q: str | None,
        category: str | None,
        level: str | None,
        cursor: str | None,
        limit: int,
    ) -> Page[Book]: ...

    async def copy_counts(self, book_ids: list[UUID]) -> dict[UUID, tuple[int, int]]:
        """(copies held, copies on the shelf) per book; withdrawn and lost copies don't count."""
        ...

    async def add_copies(self, copies: list[Copy]) -> None:
        """Raises Conflict (``accession_taken``) if a code is already used."""
        ...

    async def copies_of(self, book_id: UUID) -> list[Copy]: ...

    async def get_copy(self, copy_id: UUID, *, for_update: bool = False) -> Copy | None: ...

    async def copy_by_accession(
        self, accession: str, *, for_update: bool = False
    ) -> Copy | None: ...

    async def save_copy(self, copy: Copy) -> None: ...

    async def add_loan(self, loan: Loan) -> None: ...

    async def get_loan(self, loan_id: UUID, *, for_update: bool = False) -> Loan | None: ...

    async def open_loan_of(self, copy_id: UUID, *, for_update: bool = False) -> Loan | None: ...

    async def save_loan(self, loan: Loan) -> None: ...

    async def borrower_load(self, borrower_id: UUID, today: date) -> tuple[int, int]:
        """(open loans, overdue loans) of the borrower."""
        ...

    async def loans(
        self,
        *,
        borrower_ids: set[UUID] | None,
        status: LoanStatus | None,
        overdue_on: date | None,
        cursor: str | None,
        limit: int,
    ) -> Page[Loan]: ...

    async def due_for_reminder(self, today: date, limit: int) -> list[Loan]:
        """Overdue open loans not reminded in the last week, across schools for the worker."""
        ...
