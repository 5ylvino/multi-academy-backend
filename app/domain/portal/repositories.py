"""Read models for the home dashboards: counts and totals across features, in one query each.

Every method takes an optional set of class ids. ``None`` means the whole school; a set limits
the figures to those classes (a section leader's or a per-section bursar's part of the school).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Protocol
from uuid import UUID


@dataclass(frozen=True, slots=True)
class FeeTotals:
    billed_minor: int
    paid_minor: int
    outstanding_minor: int
    overdue_invoices: int
    students_owing: int


@dataclass(frozen=True, slots=True)
class DayAttendance:
    """One day's registers: marks by status, and which classes have taken theirs."""

    by_status: dict[str, int]
    classes_marked: set[UUID]


class PortalRepository(Protocol):
    async def class_sizes(self, session_id: UUID, class_ids: set[UUID] | None) -> dict[UUID, int]:
        """Active enrolments per class this session."""
        ...

    async def day_attendance(self, day: date, class_ids: set[UUID] | None) -> DayAttendance: ...

    async def fee_totals(
        self, term_id: UUID, currency: str, today: date, class_ids: set[UUID] | None
    ) -> FeeTotals:
        """This term's invoices (voids left out)."""
        ...

    async def collected(
        self,
        start: date,
        end: date,
        currency: str,
        session_id: UUID | None,
        class_ids: set[UUID] | None,
    ) -> int:
        """Money received in the date range, net of reversals."""
        ...

    async def open_proofs(self, session_id: UUID | None, class_ids: set[UUID] | None) -> int:
        """Payment proofs waiting for review."""
        ...

    async def checkouts_needing_review(self) -> int: ...

    async def sheet_counts(self, term_id: UUID, class_ids: set[UUID] | None) -> dict[str, int]:
        """Score sheets this term by status."""
        ...
