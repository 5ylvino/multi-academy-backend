"""What the importer reads from an old school database, as plain records.

The adapter (``app.infrastructure.legacy``) reads them in one consistent, read-only snapshot.
Text stays as the old system stored it; ``app.domain.migration.mapping`` interprets it.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Protocol


@dataclass(frozen=True, slots=True)
class OldUser:
    id: str
    email: str
    name: str
    phone: str | None
    password_hash: str | None
    roles: str | None
    is_active: bool
    archived: bool
    school_level: str | None
    gender: str | None
    admission_no: str | None


@dataclass(frozen=True, slots=True)
class OldSession:
    id: str
    name: str
    start_date: str | None
    end_date: str | None
    is_current: bool


@dataclass(frozen=True, slots=True)
class OldTerm:
    id: str
    session_id: str
    name: str
    code: str | None
    start_date: str | None
    end_date: str | None
    is_current: bool


@dataclass(frozen=True, slots=True)
class OldClass:
    id: str
    name: str
    code: str | None
    school_level: str | None
    class_teacher_id: str | None
    capacity: int | None
    active: bool


@dataclass(frozen=True, slots=True)
class OldSubject:
    id: str
    name: str
    code: str | None
    school_level: str | None
    class_ids: str | None
    active: bool


@dataclass(frozen=True, slots=True)
class OldLink:
    """A pair: (class, teacher), (subject, teacher), (parent, student) or (student, class)."""

    left: str
    right: str
    created_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class OldAttendance:
    student_id: str
    class_id: str | None
    date: str
    status: str
    notes: str | None
    marked_by: str | None


@dataclass(frozen=True, slots=True)
class OldReportCard:
    """One student's results for a term, as the old system generated them."""

    id: str
    term_id: str
    class_id: str
    student_id: str
    subjects: str | None  # JSON text: one record per subject
    approved: bool
    approved_at: datetime | None
    generated_at: datetime | None
    days_open: int
    days_present: int
    days_absent: int


@dataclass(frozen=True, slots=True)
class OldBalance:
    """What a student owed and had in hand in the old system."""

    student_id: str
    owed: Decimal  # open invoices less what was paid against each
    credit: Decimal  # advance payments held for the student
    open_invoices: int
    payments_unlinked: bool  # the old database can't tie payments to invoices


@dataclass(frozen=True, slots=True)
class OldFeeAdjustment:
    """A scholarship or refunds the old system kept beside a student's invoices.

    The old system never netted either into invoice status or its debtors list, so they are
    not in :class:`OldBalance`; the importer lists them for the bursar to act on.
    """

    student_id: str
    kind: str  # "scholarship" (one active award) or "refund" (all completed refunds)
    title: str
    amount: Decimal | None
    percent: Decimal | None
    count: int = 1


class LegacySource(Protocol):
    """One old school database, read in a single consistent snapshot."""

    async def users(self) -> list[OldUser]: ...

    async def sessions(self) -> list[OldSession]: ...

    async def terms(self) -> list[OldTerm]: ...

    async def classes(self) -> list[OldClass]: ...

    async def subjects(self) -> list[OldSubject]: ...

    async def class_teachers(self) -> list[OldLink]: ...

    async def subject_teachers(self) -> list[OldLink]: ...

    async def guardians(self) -> list[OldLink]: ...

    async def enrolments(self) -> list[OldLink]: ...

    async def report_cards(self) -> list[OldReportCard]: ...

    async def balances(self) -> list[OldBalance]: ...

    async def fee_adjustments(self) -> list[OldFeeAdjustment]:
        """Active scholarships, and completed refunds summed per student."""
        ...

    def attendance(self, batch: int) -> AsyncIterator[list[OldAttendance]]:
        """Student attendance in batches, oldest first."""
        ...

    async def counts(self) -> dict[str, int]:
        """Row counts of the tables read, for the report."""
        ...
