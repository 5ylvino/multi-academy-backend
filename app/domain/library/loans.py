"""Lending copies to students and staff.

A borrower may hold a few copies at a time (fewer for students) and can't borrow while any loan
is overdue. A loan can be renewed twice if it isn't overdue. Returning puts the copy back on the
shelf; a lost copy stays recorded against the loan.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import StrEnum
from uuid import UUID

from app.domain.shared.entity import Entity
from app.domain.shared.errors import Conflict, ValidationFailed
from app.domain.shared.ids import new_id

MAX_RENEWALS = 2
MAX_LOAN_DAYS = 90


class LoanStatus(StrEnum):
    OPEN = "open"
    RETURNED = "returned"
    LOST = "lost"


@dataclass(frozen=True, slots=True)
class LendingRules:
    loan_days: int = 14
    student_limit: int = 3
    staff_limit: int = 5

    def __post_init__(self) -> None:
        if not 1 <= self.loan_days <= MAX_LOAN_DAYS:
            raise ValidationFailed(
                f"Lend for 1 to {MAX_LOAN_DAYS} days.", details={"field": "loan_days"}
            )
        for name in ("student_limit", "staff_limit"):
            if not 1 <= getattr(self, name) <= 20:
                raise ValidationFailed("Use a limit from 1 to 20.", details={"field": name})


def check_may_borrow(*, open_loans: int, overdue: int, limit: int) -> None:
    if overdue:
        raise Conflict(
            "Return the overdue book first.", code="loan_overdue", details={"overdue": overdue}
        )
    if open_loans >= limit:
        raise Conflict(
            f"Already holding {open_loans} books, the most allowed.",
            code="loan_limit",
            details={"limit": limit},
        )


@dataclass(kw_only=True, eq=False)
class Loan(Entity):
    tenant_id: UUID
    copy_id: UUID
    book_id: UUID
    borrower_id: UUID
    issued_by: UUID
    issued_at: datetime
    due_on: date
    status: LoanStatus = LoanStatus.OPEN
    renewals: int = 0
    returned_at: datetime | None = None
    closed_by: UUID | None = None
    reminded_on: date | None = None

    @classmethod
    def issue(
        cls,
        *,
        tenant_id: UUID,
        copy_id: UUID,
        book_id: UUID,
        borrower_id: UUID,
        by: UUID,
        now: datetime,
        today: date,
        due_on: date | None,
        rules: LendingRules,
    ) -> Loan:
        due = due_on or today + timedelta(days=rules.loan_days)
        if due <= today or due > today + timedelta(days=MAX_LOAN_DAYS):
            raise ValidationFailed(
                f"Pick a due date within {MAX_LOAN_DAYS} days.", details={"field": "due_on"}
            )
        return cls(
            id=new_id(),
            tenant_id=tenant_id,
            copy_id=copy_id,
            book_id=book_id,
            borrower_id=borrower_id,
            issued_by=by,
            issued_at=now,
            due_on=due,
        )

    def overdue(self, today: date) -> bool:
        return self.status is LoanStatus.OPEN and self.due_on < today

    def _open(self) -> None:
        if self.status is not LoanStatus.OPEN:
            raise Conflict("This loan is closed.", code="loan_closed")

    def renew(self, *, today: date, rules: LendingRules) -> None:
        self._open()
        if self.overdue(today):
            raise Conflict(
                "An overdue book can't be renewed. Return it first.", code="loan_overdue"
            )
        if self.renewals >= MAX_RENEWALS:
            raise Conflict(f"Already renewed {MAX_RENEWALS} times.", code="renewal_limit")
        self.due_on = max(self.due_on, today) + timedelta(days=rules.loan_days)
        self.renewals += 1

    def give_back(self, *, by: UUID, now: datetime) -> None:
        self._open()
        self.status = LoanStatus.RETURNED
        self.returned_at, self.closed_by = now, by

    def lose(self, *, by: UUID, now: datetime) -> None:
        self._open()
        self.status = LoanStatus.LOST
        self.returned_at, self.closed_by = now, by
