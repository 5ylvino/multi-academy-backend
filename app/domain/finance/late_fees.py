"""Late fees: a school's optional charge on fees left unpaid past the due date.

Off until the school turns it on. When on, each invoice that stays overdue past the grace
period gets one late fee, issued as its own invoice so the original stays exactly as the parent
first saw it. A fee is charged at most once per invoice: waiving it means voiding the late-fee
invoice, and a voided fee is never charged again.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import StrEnum
from uuid import UUID

from app.domain.finance.billing import Invoice, InvoiceKind, InvoiceLine
from app.domain.shared.errors import ValidationFailed
from app.domain.shared.money import MAX_MINOR, Money

MAX_GRACE_DAYS = 90
#: A late fee above a quarter of what is overdue would be punitive, so the rate stops there.
MAX_PERCENT_BP = 2_500
DEFAULT_PERCENT_BP = 500  # 5 %
DEFAULT_GRACE_DAYS = 7

#: Invoices that can attract a late fee. A late fee itself never does.
CHARGEABLE = frozenset({InvoiceKind.TERM, InvoiceKind.ADHOC, InvoiceKind.BALANCE_FORWARD})


class LateFeeKind(StrEnum):
    FLAT = "flat"  # the same amount on every overdue invoice
    PERCENT = "percent"  # a share of what is overdue


@dataclass(frozen=True, slots=True)
class LateFeeRules:
    """Amounts are minor units in the school's currency."""

    enabled: bool = False
    kind: LateFeeKind = LateFeeKind.PERCENT
    flat_minor: int = 0
    percent_bp: int = DEFAULT_PERCENT_BP
    grace_days: int = DEFAULT_GRACE_DAYS
    #: Most a percentage fee may come to on one invoice; ``None`` means no cap.
    cap_minor: int | None = None
    #: Who last saved the rules. Automatic charges are issued under their name, since turning
    #: the rules on is what authorises them.
    set_by: UUID | None = None

    def changed(
        self,
        *,
        by: UUID,
        enabled: bool | None = None,
        kind: LateFeeKind | None = None,
        flat_minor: int | None = None,
        percent_bp: int | None = None,
        grace_days: int | None = None,
        cap_minor: int | None = None,
        clear_cap: bool = False,
    ) -> LateFeeRules:
        new = LateFeeRules(
            enabled=self.enabled if enabled is None else enabled,
            kind=self.kind if kind is None else kind,
            flat_minor=self.flat_minor if flat_minor is None else flat_minor,
            percent_bp=self.percent_bp if percent_bp is None else percent_bp,
            grace_days=self.grace_days if grace_days is None else grace_days,
            cap_minor=None if clear_cap else (self.cap_minor if cap_minor is None else cap_minor),
            set_by=by,
        )
        new.check()
        return new

    def check(self) -> None:
        if not 0 <= self.flat_minor <= MAX_MINOR:
            raise ValidationFailed("Enter a valid amount.", details={"field": "flat_minor"})
        if not 1 <= self.percent_bp <= MAX_PERCENT_BP:
            raise ValidationFailed(
                "Pick a percentage above 0% and at most 25%.", details={"field": "percent_bp"}
            )
        if not 0 <= self.grace_days <= MAX_GRACE_DAYS:
            raise ValidationFailed(
                f"Pick a grace period from 0 to {MAX_GRACE_DAYS} days.",
                details={"field": "grace_days"},
            )
        if self.cap_minor is not None and not 1 <= self.cap_minor <= MAX_MINOR:
            raise ValidationFailed(
                "The cap must be a positive amount.", details={"field": "cap_minor"}
            )
        if self.enabled and self.kind is LateFeeKind.FLAT and self.flat_minor <= 0:
            raise ValidationFailed(
                "Set the late fee amount before turning on a flat fee.",
                details={"field": "flat_minor"},
                code="late_fee_amount_needed",
            )

    def cutoff(self, today: date) -> date:
        """Anything due on or before this day and still unpaid is late. A fee due on the 14th
        with 7 grace days may be paid up to the 21st; it is late from the 22nd."""
        return today - timedelta(days=self.grace_days + 1)

    def overdue_on(self, invoice: Invoice, today: date) -> Money:
        """What is still unpaid past its due date and the grace days."""
        return invoice.due_now(self.cutoff(today))

    def fee_for(self, invoice: Invoice, today: date) -> Money:
        """The late fee this invoice has earned by ``today``; zero when it has earned none."""
        zero = Money.zero(invoice.currency)
        if not self.enabled or invoice.kind not in CHARGEABLE:
            return zero
        overdue = self.overdue_on(invoice, today)
        if overdue.amount_minor <= 0:
            return zero
        if self.kind is LateFeeKind.FLAT:
            return Money(self.flat_minor, invoice.currency)
        fee = overdue.share(self.percent_bp)
        if self.cap_minor is not None:
            fee = fee.min(Money(self.cap_minor, invoice.currency))
        return fee

    def describe(self, currency: str) -> str:
        if self.kind is LateFeeKind.FLAT:
            return str(Money(self.flat_minor, currency))
        percent = f"{self.percent_bp / 100:g}%"
        if self.cap_minor is not None:
            return f"{percent} of the overdue amount, at most {Money(self.cap_minor, currency)}"
        return f"{percent} of the overdue amount"


def charge(
    source: Invoice,
    rules: LateFeeRules,
    *,
    number: str,
    today: date,
    by: UUID,
    now: datetime,
) -> Invoice | None:
    """The late-fee invoice for ``source``, due at once, or ``None`` if nothing is owed.

    The caller makes sure ``source`` has no late fee yet (the database refuses a second one).
    """
    fee = rules.fee_for(source, today)
    if fee.is_zero:
        return None
    return Invoice.issue(
        tenant_id=source.tenant_id,
        number=number,
        kind=InvoiceKind.LATE_FEE,
        student_id=source.student_id,
        class_id=source.class_id,
        session_id=source.session_id,
        term_id=source.term_id,
        currency=source.currency,
        lines=[InvoiceLine(description=f"Late fee on invoice {source.number}", amount=fee)],
        scholarships=[],
        due_on=today,
        today=today,
        by=by,
        now=now,
        late_fee_for=source.id,
    )
