from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest

from app.domain.finance.billing import Invoice, InvoiceKind, InvoiceLine, InvoiceStatus
from app.domain.finance.late_fees import LateFeeKind, LateFeeRules, charge
from app.domain.finance.plans import InstalmentPlan, PlanPart
from app.domain.shared.errors import ValidationFailed
from app.domain.shared.money import Money

NOW = datetime(2026, 9, 1, tzinfo=UTC)
DUE = date(2026, 9, 14)
BY = uuid4()


def _ngn(minor: int) -> Money:
    return Money(minor, "NGN")


def _invoice(
    amount: int = 10_000_000,
    *,
    kind: InvoiceKind = InvoiceKind.TERM,
    plan: InstalmentPlan | None = None,
) -> Invoice:
    return Invoice.issue(
        tenant_id=uuid4(),
        number="INV-2026-000001",
        kind=kind,
        student_id=uuid4(),
        class_id=None,
        session_id=None,
        term_id=uuid4(),
        currency="NGN",
        lines=[InvoiceLine("Tuition", _ngn(amount))],
        scholarships=[],
        due_on=DUE,
        today=DUE - timedelta(days=14),
        by=BY,
        now=NOW,
        plan=plan,
        term_start=DUE,
    )


ON = LateFeeRules().changed(by=BY, enabled=True)


def test_off_by_default_with_sensible_defaults() -> None:
    rules = LateFeeRules()
    assert not rules.enabled
    assert (rules.kind, rules.percent_bp, rules.grace_days, rules.cap_minor) == (
        LateFeeKind.PERCENT,
        500,
        7,
        None,
    )
    assert rules.fee_for(_invoice(), DUE + timedelta(days=60)).is_zero


def test_grace_days_are_counted_from_the_due_date() -> None:
    invoice = _invoice()
    assert ON.fee_for(invoice, DUE + timedelta(days=7)).is_zero
    assert ON.fee_for(invoice, DUE + timedelta(days=8)) == _ngn(500_000)
    no_grace = ON.changed(by=BY, grace_days=0)
    assert no_grace.fee_for(invoice, DUE).is_zero  # due today is not late yet
    assert no_grace.fee_for(invoice, DUE + timedelta(days=1)) == _ngn(500_000)


def test_percent_is_of_the_overdue_part_and_capped() -> None:
    invoice = _invoice()
    invoice.apply(_ngn(4_000_000))
    late = DUE + timedelta(days=30)
    assert ON.fee_for(invoice, late) == _ngn(300_000)
    capped = ON.changed(by=BY, cap_minor=100_000)
    assert capped.fee_for(invoice, late) == _ngn(100_000)
    assert capped.changed(by=BY, clear_cap=True).cap_minor is None


def test_instalments_count_only_what_has_fallen_due() -> None:
    plan = InstalmentPlan.create(
        tenant_id=uuid4(),
        name="60/40",
        parts=[PlanPart(share_bp=6000, days_after_start=0), PlanPart(4000, 45)],
        now=NOW,
    )
    invoice = _invoice(plan=plan)
    late = DUE + timedelta(days=10)
    assert ON.fee_for(invoice, late) == _ngn(300_000)  # 5% of the 60% part
    invoice.apply(_ngn(6_000_000))
    assert ON.fee_for(invoice, late).is_zero


def test_flat_fee_needs_an_amount() -> None:
    with pytest.raises(ValidationFailed) as err:
        ON.changed(by=BY, kind=LateFeeKind.FLAT)
    assert err.value.code == "late_fee_amount_needed"
    flat = ON.changed(by=BY, kind=LateFeeKind.FLAT, flat_minor=250_000)
    assert flat.fee_for(_invoice(), DUE + timedelta(days=8)) == _ngn(250_000)
    assert flat.describe("NGN") == "NGN 2,500.00"


@pytest.mark.parametrize(
    "change",
    [{"percent_bp": 0}, {"percent_bp": 2501}, {"grace_days": 91}, {"cap_minor": 0}],
)
def test_out_of_range_rules(change: dict[str, int]) -> None:
    with pytest.raises(ValidationFailed):
        ON.changed(by=BY, **change)


def test_paid_void_and_late_fee_invoices_take_no_fee() -> None:
    late = DUE + timedelta(days=30)
    paid = _invoice()
    paid.apply(_ngn(10_000_000))
    assert paid.status is InvoiceStatus.PAID
    assert ON.fee_for(paid, late).is_zero
    void = _invoice()
    void.void(reason="Billed twice", by=BY, now=NOW)
    assert ON.fee_for(void, late).is_zero
    fee = charge(_invoice(), ON, number="INV-2026-000002", today=late, by=BY, now=NOW)
    assert fee is not None
    assert ON.fee_for(fee, late + timedelta(days=30)).is_zero


def test_charge_issues_a_separate_invoice_due_at_once() -> None:
    source = _invoice()
    late = DUE + timedelta(days=8)
    fee = charge(source, ON, number="INV-2026-000002", today=late, by=BY, now=NOW)
    assert fee is not None
    assert fee.kind is InvoiceKind.LATE_FEE
    assert fee.late_fee_for == source.id
    assert (fee.student_id, fee.term_id, fee.due_on) == (source.student_id, source.term_id, late)
    assert fee.total == _ngn(500_000)
    assert fee.lines[0].description == "Late fee on invoice INV-2026-000001"
    assert source.total == _ngn(10_000_000)  # the original is untouched
    assert charge(source, ON, number="x", today=DUE + timedelta(days=7), by=BY, now=NOW) is None


def test_late_fee_invoice_must_name_its_source() -> None:
    with pytest.raises(ValidationFailed):
        _invoice(kind=InvoiceKind.LATE_FEE)
