from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest

from app.domain.library.catalogue import Copy, CopyStatus, clean_accession, clean_isbn
from app.domain.library.loans import LendingRules, Loan, LoanStatus, check_may_borrow
from app.domain.shared.errors import Conflict, ValidationFailed

NOW = datetime(2026, 11, 30, 9, tzinfo=UTC)
TODAY = date(2026, 11, 30)


def test_isbn_and_accession() -> None:
    assert clean_isbn("978-0-385-47454-2") == "9780385474542"
    assert clean_isbn("0-385-47454-7") == "0385474547"
    assert clean_isbn("080442957X") == "080442957X"
    assert clean_isbn("  ") is None
    for bad in ("9780385474543", "12345", "0385474548"):
        with pytest.raises(ValidationFailed):
            clean_isbn(bad)
    assert clean_accession(" lib-001 ") == "LIB-001"
    with pytest.raises(ValidationFailed):
        clean_accession("has space")


def test_rules_and_limits() -> None:
    with pytest.raises(ValidationFailed):
        LendingRules(loan_days=0)
    with pytest.raises(ValidationFailed):
        LendingRules(student_limit=21)
    check_may_borrow(open_loans=2, overdue=0, limit=3)
    with pytest.raises(Conflict, match="overdue"):
        check_may_borrow(open_loans=0, overdue=1, limit=3)
    with pytest.raises(Conflict) as err:
        check_may_borrow(open_loans=3, overdue=0, limit=3)
    assert err.value.code == "loan_limit"


def test_copy_and_loan_lifecycle() -> None:
    copy = Copy.new(tenant_id=uuid4(), book_id=uuid4(), accession="A1", now=NOW)
    copy.lend()
    with pytest.raises(Conflict):
        copy.lend()
    with pytest.raises(Conflict):
        copy.withdraw("Torn")
    copy.shelve()
    copy.withdraw("Torn")
    assert (copy.status, copy.note) == (CopyStatus.WITHDRAWN, "Torn")

    rules = LendingRules(loan_days=7)

    def issue(due_on: date | None = None) -> Loan:
        return Loan.issue(
            tenant_id=uuid4(),
            copy_id=uuid4(),
            book_id=uuid4(),
            borrower_id=uuid4(),
            by=uuid4(),
            now=NOW,
            today=TODAY,
            due_on=due_on,
            rules=rules,
        )

    loan = issue()
    assert loan.due_on == TODAY + timedelta(days=7)
    for bad in (TODAY, TODAY + timedelta(days=91)):
        with pytest.raises(ValidationFailed):
            issue(bad)
    loan.renew(today=TODAY, rules=rules)
    loan.renew(today=TODAY, rules=rules)
    with pytest.raises(Conflict) as err:
        loan.renew(today=TODAY, rules=rules)
    assert err.value.code == "renewal_limit"
    assert loan.due_on == TODAY + timedelta(days=21)
    assert loan.overdue(TODAY + timedelta(days=22))
    with pytest.raises(Conflict):
        issue().renew(today=TODAY + timedelta(days=30), rules=rules)
    loan.give_back(by=uuid4(), now=NOW)
    assert loan.status is LoanStatus.RETURNED
    assert not loan.overdue(date(2030, 1, 1))
    with pytest.raises(Conflict):
        loan.lose(by=uuid4(), now=NOW)
