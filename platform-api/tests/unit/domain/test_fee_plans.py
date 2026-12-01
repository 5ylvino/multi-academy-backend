from __future__ import annotations

from datetime import UTC, date, datetime
from uuid import UUID, uuid4

import pytest

from app.domain.finance.plans import (
    DiscountRules,
    Instalment,
    InstalmentPlan,
    PlanPart,
    check_parts,
    due_by,
    families,
    family_discounts,
    progress,
)
from app.domain.shared.errors import ValidationFailed
from app.domain.shared.money import Money

NOW = datetime(2026, 9, 1, tzinfo=UTC)
START = date(2026, 9, 14)


def _ngn(minor: int) -> Money:
    return Money(minor, "NGN")


def _plan(*parts: tuple[int, int]) -> InstalmentPlan:
    return InstalmentPlan.create(
        tenant_id=uuid4(),
        name="  60/40   by mid-term ",
        parts=[PlanPart(share_bp=s, days_after_start=d) for s, d in parts],
        now=NOW,
    )


def test_plan_name_is_tidied() -> None:
    assert _plan((6000, 0), (4000, 42)).name == "60/40 by mid-term"


@pytest.mark.parametrize(
    ("parts", "code"),
    [
        ([(10000, 0)], "validation_failed"),
        ([(2000, d) for d in range(0, 70, 10)], "validation_failed"),
        ([(5000, 0), (4000, 30)], "shares_not_100"),
        ([(10000, 0), (0, 30)], "shares_not_100"),
        ([(5000, 0), (5000, 0)], "parts_out_of_order"),
        ([(5000, 30), (5000, 10)], "parts_out_of_order"),
        ([(5000, -1), (5000, 10)], "parts_out_of_order"),
        ([(5000, 0), (5000, 241)], "parts_out_of_order"),
    ],
)
def test_invalid_parts(parts: list[tuple[int, int]], code: str) -> None:
    with pytest.raises(ValidationFailed) as err:
        check_parts(PlanPart(share_bp=s, days_after_start=d) for s, d in parts)
    assert err.value.code == code


def test_schedule_puts_remainder_on_last_part_and_past_dates_on_today() -> None:
    plan = _plan((3333, 0), (3333, 30), (3334, 60))
    parts = plan.schedule(_ngn(100_001), term_start=START, today=date(2026, 10, 1))
    assert [p.amount.amount_minor for p in parts] == [33_330, 33_330, 33_341]
    assert sum(p.amount.amount_minor for p in parts) == 100_001
    assert [p.due_on for p in parts] == [date(2026, 10, 1), date(2026, 10, 14), date(2026, 11, 13)]


def test_schedule_drops_zero_parts() -> None:
    plan = _plan((5000, 0), (5000, 30))
    assert len(plan.schedule(_ngn(1), term_start=START, today=START)) == 1


def test_update_revalidates() -> None:
    plan = _plan((6000, 0), (4000, 42))
    plan.update(name="Thirds", parts=None)
    assert plan.name == "Thirds"
    with pytest.raises(ValidationFailed):
        plan.update(name=None, parts=[PlanPart(share_bp=10000, days_after_start=0)])
    with pytest.raises(ValidationFailed):
        plan.update(name="   ", parts=None)


def test_progress_and_due_by_settle_parts_in_order() -> None:
    parts = [
        Instalment(due_on=date(2026, 9, 14), amount=_ngn(6_000)),
        Instalment(due_on=date(2026, 10, 26), amount=_ngn(4_000)),
    ]
    statuses = progress(parts, _ngn(7_000))
    assert [(s.paid.amount_minor, s.settled) for s in statuses] == [(6_000, True), (1_000, False)]
    assert due_by(parts, _ngn(0), date(2026, 9, 20)).amount_minor == 6_000
    assert due_by(parts, _ngn(6_000), date(2026, 9, 20)).is_zero
    assert due_by(parts, _ngn(7_000), date(2026, 10, 26)).amount_minor == 3_000


def test_discount_rules_bounds() -> None:
    rules = DiscountRules().changed(second_child_bp=1000)
    assert rules.any
    assert rules.third_child_bp == 0
    assert not DiscountRules().any
    with pytest.raises(ValidationFailed):
        rules.changed(staff_child_bp=5001)
    with pytest.raises(ValidationFailed):
        rules.changed(third_child_bp=-1)


def _ids(n: int) -> list[UUID]:
    return sorted((uuid4() for _ in range(n)), key=str)


def test_families_join_through_shared_guardians() -> None:
    a, b, c, d, e = _ids(5)
    mum, dad, aunt, other = _ids(4)
    groups = families({a: {mum}, b: {mum, dad}, c: {dad, aunt}, d: {other}, e: set()})
    assert sorted(map(len, groups)) == [1, 1, 3]
    assert {a, b, c} in groups


def test_family_discounts_rank_by_seniority_and_take_the_better_discount() -> None:
    a, b, c, d = _ids(4)
    mum, staff = _ids(2)
    rules = DiscountRules(second_child_bp=1000, third_child_bp=2000, staff_child_bp=1500)
    out = family_discounts(
        rules,
        guardians={a: {mum}, b: {mum}, c: {mum}, d: {staff}},
        seniority={a: 1, b: 9, c: 5, d: 3},
        staff_children={c, d},
    )
    assert b not in out  # most senior pays the full fee
    assert out[c] == ("Staff child discount", 1500)  # better than the second-child 10%
    assert out[a] == ("Third child discount", 2000)
    assert out[d] == ("Staff child discount", 1500)


def test_no_rules_no_discounts() -> None:
    a, b = _ids(2)
    mum = uuid4()
    assert (
        family_discounts(
            DiscountRules(), guardians={a: {mum}, b: {mum}}, seniority={}, staff_children={a}
        )
        == {}
    )
