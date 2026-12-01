"""Instalment plans and family discounts.

Nigerian schools commonly let parents pay a term's fees in parts, for example 60% at resumption
and 40% by mid-term. A plan names each part's share and how many days after the term starts it
is due; applying it to a term invoice gives that invoice its schedule. Payments settle the parts
in order, so "due now" is what the schedule says should be paid by today, less what is paid.

Family discounts are school rules applied when a term is billed: a percentage off for the
second child of a family, another for the third and later children, and one for children of the
school's own staff. A family is the students who share a guardian. The most senior child (by
level) pays the full fee, the next one the second-child rate and so on. A child gets the better
of the family and staff discounts, never both; scholarships still apply on top.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from itertools import pairwise
from uuid import UUID

from app.domain.shared.entity import Entity
from app.domain.shared.errors import ValidationFailed
from app.domain.shared.ids import new_id
from app.domain.shared.money import BASIS_POINTS, Money

MIN_PARTS = 2
MAX_PARTS = 6
MAX_OFFSET_DAYS = 240
MAX_DISCOUNT_BP = 5_000  # 50%: more than that is a scholarship decision, not a family rule


@dataclass(frozen=True, slots=True)
class PlanPart:
    share_bp: int  # basis points of the invoice total: 6 000 = 60 %
    days_after_start: int


@dataclass(frozen=True, slots=True)
class Instalment:
    due_on: date
    amount: Money


@dataclass(frozen=True, slots=True)
class InstalmentStatus:
    due_on: date
    amount: Money
    paid: Money

    @property
    def settled(self) -> bool:
        return self.paid >= self.amount


def check_parts(parts: Iterable[PlanPart]) -> tuple[PlanPart, ...]:
    clean = tuple(parts)
    if not MIN_PARTS <= len(clean) <= MAX_PARTS:
        raise ValidationFailed(
            f"A plan has {MIN_PARTS} to {MAX_PARTS} parts.", details={"field": "parts"}
        )
    if any(p.share_bp < 1 for p in clean) or sum(p.share_bp for p in clean) != BASIS_POINTS:
        raise ValidationFailed(
            "The parts must add up to 100%.", details={"field": "parts"}, code="shares_not_100"
        )
    days = [p.days_after_start for p in clean]
    if days[0] < 0 or days[-1] > MAX_OFFSET_DAYS or any(b <= a for a, b in pairwise(days)):
        raise ValidationFailed(
            f"Each part is due later than the one before, within {MAX_OFFSET_DAYS} days of the "
            "term starting.",
            details={"field": "parts"},
            code="parts_out_of_order",
        )
    return clean


@dataclass(kw_only=True, eq=False)
class InstalmentPlan(Entity):
    tenant_id: UUID
    name: str
    parts: tuple[PlanPart, ...]
    active: bool = True
    created_at: datetime

    @classmethod
    def create(
        cls, *, tenant_id: UUID, name: str, parts: Iterable[PlanPart], now: datetime
    ) -> InstalmentPlan:
        return cls(
            id=new_id(),
            tenant_id=tenant_id,
            name=_name(name),
            parts=check_parts(parts),
            created_at=now,
        )

    def update(self, *, name: str | None, parts: Iterable[PlanPart] | None) -> None:
        if name is not None:
            self.name = _name(name)
        if parts is not None:
            self.parts = check_parts(parts)

    def schedule(self, amount: Money, *, term_start: date, today: date) -> list[Instalment]:
        """Split ``amount`` by share; any rounding remainder goes on the last part. A part
        whose date has passed is due today."""
        out: list[Instalment] = []
        left = amount
        for i, part in enumerate(self.parts):
            share = left if i == len(self.parts) - 1 else amount.share(part.share_bp)
            left = left - share
            due = max(term_start + timedelta(days=part.days_after_start), today)
            out.append(Instalment(due_on=due, amount=share))
        return [i for i in out if not i.amount.is_zero]


def _name(value: str) -> str:
    clean = " ".join(value.split())
    if not 1 <= len(clean) <= 60:
        raise ValidationFailed("Enter a name of up to 60 characters.", details={"field": "name"})
    return clean


def progress(instalments: list[Instalment], paid: Money) -> list[InstalmentStatus]:
    """Each part with what has been paid against it, settling parts in order."""
    left = paid
    out = []
    for part in instalments:
        covered = left.min(part.amount)
        left = left - covered
        out.append(InstalmentStatus(due_on=part.due_on, amount=part.amount, paid=covered))
    return out


def due_by(instalments: list[Instalment], paid: Money, today: date) -> Money:
    """What the schedule says should be paid by ``today`` and isn't yet."""
    owed = Money.zero(paid.currency)
    for status in progress(instalments, paid):
        if status.due_on <= today:
            owed = owed + (status.amount - status.paid)
    return owed


# ---- family discounts -------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DiscountRules:
    second_child_bp: int = 0
    third_child_bp: int = 0  # third and later children
    staff_child_bp: int = 0

    def changed(
        self,
        *,
        second_child_bp: int | None = None,
        third_child_bp: int | None = None,
        staff_child_bp: int | None = None,
    ) -> DiscountRules:
        new = DiscountRules(
            second_child_bp=self.second_child_bp if second_child_bp is None else second_child_bp,
            third_child_bp=self.third_child_bp if third_child_bp is None else third_child_bp,
            staff_child_bp=self.staff_child_bp if staff_child_bp is None else staff_child_bp,
        )
        for field, value in (
            ("second_child_bp", new.second_child_bp),
            ("third_child_bp", new.third_child_bp),
            ("staff_child_bp", new.staff_child_bp),
        ):
            if not 0 <= value <= MAX_DISCOUNT_BP:
                raise ValidationFailed("Pick a discount from 0% to 50%.", details={"field": field})
        return new

    @property
    def any(self) -> bool:
        return bool(self.second_child_bp or self.third_child_bp or self.staff_child_bp)


def families(guardians: Mapping[UUID, set[UUID]]) -> list[set[UUID]]:
    """Group students who share any guardian (transitively). Students with no guardian
    on record are each their own family."""
    parent: dict[UUID, UUID] = {s: s for s in guardians}

    def root(x: UUID) -> UUID:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    first_child: dict[UUID, UUID] = {}
    for student, adults in guardians.items():
        for adult in adults:
            if adult in first_child:
                a, b = root(student), root(first_child[adult])
                if a != b:
                    parent[max(a, b, key=str)] = min(a, b, key=str)
            else:
                first_child[adult] = student
    groups: dict[UUID, set[UUID]] = {}
    for student in guardians:
        groups.setdefault(root(student), set()).add(student)
    return list(groups.values())


def family_discounts(
    rules: DiscountRules,
    *,
    guardians: Mapping[UUID, set[UUID]],
    seniority: Mapping[UUID, int],
    staff_children: set[UUID],
) -> dict[UUID, tuple[str, int]]:
    """Each student's family or staff discount as (description, basis points).

    ``seniority`` is the level order of each student's class (higher is more senior); ties are
    broken by id so the result never depends on input order.
    """
    out: dict[UUID, tuple[str, int]] = {}
    for family in families(guardians):
        ordered = sorted(family, key=lambda s: (-seniority.get(s, 0), str(s)))
        for position, student in enumerate(ordered):
            best: tuple[str, int] | None = None
            if position == 1 and rules.second_child_bp:
                best = ("Second child discount", rules.second_child_bp)
            elif position >= 2 and rules.third_child_bp:
                best = ("Third child discount", rules.third_child_bp)
            if (
                student in staff_children
                and rules.staff_child_bp
                and (best is None or rules.staff_child_bp > best[1])
            ):
                best = ("Staff child discount", rules.staff_child_bp)
            if best is not None:
                out[student] = best
    return out


__all__ = [
    "DiscountRules",
    "Instalment",
    "InstalmentPlan",
    "InstalmentStatus",
    "PlanPart",
    "check_parts",
    "due_by",
    "families",
    "family_discounts",
    "progress",
]
