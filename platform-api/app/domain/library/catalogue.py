"""Books and their copies.

A book is a catalogue entry (title, authors, ISBN). Each physical copy has its own accession
number, which is what the librarian scans. Copies are never deleted: one that leaves the
library is withdrawn, so its loan history stays.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from app.domain.shared.entity import Entity
from app.domain.shared.errors import Conflict, ValidationFailed
from app.domain.shared.ids import new_id

LEVELS = frozenset({"nursery", "primary", "secondary"})
_ACCESSION = re.compile(r"^[A-Z0-9][A-Z0-9/._-]{0,31}$")


def clean_isbn(value: str | None) -> str | None:
    """ISBN-10 or ISBN-13 with a valid check digit, stored without dashes or spaces."""
    if value is None or not value.strip():
        return None
    digits = re.sub(r"[\s-]", "", value).upper()
    if re.fullmatch(r"\d{9}[\dX]", digits):
        total = sum((10 - i) * (10 if c == "X" else int(c)) for i, c in enumerate(digits))
        if total % 11 == 0:
            return digits
    elif re.fullmatch(r"\d{13}", digits):
        total = sum(int(c) * (1 if i % 2 == 0 else 3) for i, c in enumerate(digits))
        if total % 10 == 0:
            return digits
    raise ValidationFailed("This ISBN isn't valid.", details={"field": "isbn"})


def clean_accession(value: str) -> str:
    code = value.strip().upper()
    if not _ACCESSION.match(code):
        raise ValidationFailed(
            "Use up to 32 letters, digits, dashes, dots or slashes.",
            details={"field": "accession"},
        )
    return code


def _text(value: str | None, limit: int, field: str, *, required: bool = False) -> str | None:
    clean = " ".join((value or "").split())
    if required and len(clean) < 1:
        raise ValidationFailed("This can't be empty.", details={"field": field})
    if len(clean) > limit:
        raise ValidationFailed(f"Keep this to {limit} characters.", details={"field": field})
    return clean or None


@dataclass(kw_only=True, eq=False)
class Book(Entity):
    tenant_id: UUID
    title: str
    authors: str | None
    isbn: str | None
    publisher: str | None
    year: int | None
    category: str | None
    school_level: str | None
    shelf: str | None
    created_at: datetime
    updated_at: datetime
    active: bool = True

    @classmethod
    def new(
        cls,
        *,
        tenant_id: UUID,
        title: str,
        authors: str | None,
        isbn: str | None,
        publisher: str | None,
        year: int | None,
        category: str | None,
        school_level: str | None,
        shelf: str | None,
        now: datetime,
    ) -> Book:
        book = cls(
            id=new_id(),
            tenant_id=tenant_id,
            title="",
            authors=None,
            isbn=None,
            publisher=None,
            year=None,
            category=None,
            school_level=None,
            shelf=None,
            created_at=now,
            updated_at=now,
        )
        book.change(
            title=title,
            authors=authors,
            isbn=isbn,
            publisher=publisher,
            year=year,
            category=category,
            school_level=school_level,
            shelf=shelf,
            now=now,
        )
        return book

    def change(
        self,
        *,
        title: str,
        authors: str | None,
        isbn: str | None,
        publisher: str | None,
        year: int | None,
        category: str | None,
        school_level: str | None,
        shelf: str | None,
        now: datetime,
    ) -> None:
        if year is not None and not 1450 <= year <= now.year + 1:
            raise ValidationFailed("Give the year it was published.", details={"field": "year"})
        if school_level is not None and school_level not in LEVELS:
            raise ValidationFailed(
                "Pick nursery, primary or secondary.", details={"field": "school_level"}
            )
        self.title = _text(title, 300, "title", required=True) or ""
        self.authors = _text(authors, 300, "authors")
        self.isbn = clean_isbn(isbn)
        self.publisher = _text(publisher, 200, "publisher")
        self.year = year
        self.category = _text(category, 60, "category")
        self.school_level = school_level
        self.shelf = _text(shelf, 40, "shelf")
        self.updated_at = now


class CopyStatus(StrEnum):
    AVAILABLE = "available"
    ON_LOAN = "on_loan"
    LOST = "lost"
    WITHDRAWN = "withdrawn"


@dataclass(kw_only=True, eq=False)
class Copy(Entity):
    tenant_id: UUID
    book_id: UUID
    accession: str
    status: CopyStatus
    note: str | None
    added_at: datetime

    @classmethod
    def new(cls, *, tenant_id: UUID, book_id: UUID, accession: str, now: datetime) -> Copy:
        return cls(
            id=new_id(),
            tenant_id=tenant_id,
            book_id=book_id,
            accession=clean_accession(accession),
            status=CopyStatus.AVAILABLE,
            note=None,
            added_at=now,
        )

    def lend(self) -> None:
        if self.status is not CopyStatus.AVAILABLE:
            state = self.status.value.replace("_", " ")
            raise Conflict(
                f"Copy {self.accession} isn't on the shelf ({state}).",
                code="copy_unavailable",
            )
        self.status = CopyStatus.ON_LOAN

    def shelve(self) -> None:
        self.status = CopyStatus.AVAILABLE

    def lose(self) -> None:
        self.status = CopyStatus.LOST

    def withdraw(self, reason: str) -> None:
        if self.status is CopyStatus.ON_LOAN:
            raise Conflict("Return the copy before withdrawing it.", code="copy_on_loan")
        if self.status is CopyStatus.WITHDRAWN:
            return
        self.note = _text(reason, 300, "reason", required=True)
        self.status = CopyStatus.WITHDRAWN
