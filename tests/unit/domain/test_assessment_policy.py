from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest

from app.domain.assessment.policy import (
    DEFAULT_TRAITS,
    ResultsPolicy,
    Trait,
    TraitDomain,
    check_rating,
    plan_traits,
)
from app.domain.assessment.records import HistoricalResult
from app.domain.assessment.results import SubjectMarks, compute
from app.domain.assessment.scheme import DEFAULT_SCALE
from app.domain.shared.errors import InvalidStateTransition, ValidationFailed

A, P = TraitDomain.AFFECTIVE, TraitDomain.PSYCHOMOTOR
NOW = datetime(2026, 11, 30, tzinfo=UTC)


def test_policy_changes_and_checks() -> None:
    p = ResultsPolicy().changed(pass_mark=Decimal("45.5"), cumulative=False)
    assert (p.pass_mark, p.cumulative, p.class_positions) == (Decimal("45.50"), False, True)
    with pytest.raises(ValidationFailed):
        ResultsPolicy().changed(pass_mark=Decimal(101))


def test_defaults_have_unique_codes() -> None:
    codes = [t.code for t in DEFAULT_TRAITS]
    assert len(codes) == len(set(codes))
    assert "relationship_with_others" in codes


def test_plan_traits_retires_left_out_and_fixes_domain() -> None:
    current = [Trait("neatness", "Neatness", A, 1), Trait("crafts", "Crafts", P, 1)]
    planned = plan_traits(current, [("neatness", " Tidy  work ", A), ("music", "Music", P)])
    assert [(t.code, t.name, t.ordinal, t.active) for t in planned] == [
        ("neatness", "Tidy work", 1, True),
        ("music", "Music", 1, True),
        ("crafts", "Crafts", 1000, False),
    ]
    with pytest.raises(ValidationFailed):
        plan_traits(current, [("crafts", "Crafts", A)])
    with pytest.raises(ValidationFailed):
        plan_traits([], [("Bad Code", "x", A)])
    with pytest.raises(ValidationFailed):
        plan_traits([], [(f"t{i}", "x", A) for i in range(16)])
    with pytest.raises(ValidationFailed):
        check_rating(0)


def test_cumulative_can_be_turned_off() -> None:
    s, subject = uuid4(), uuid4()
    marks = [SubjectMarks(subject, "Maths", {s: {"exam": Decimal(80)}})]
    earlier = {(subject, s): [Decimal(40)]}
    bands = list(DEFAULT_SCALE)
    on = compute(students=[s], subjects=marks, earlier=earlier, bands=bands)
    off = compute(students=[s], subjects=marks, earlier=earlier, bands=bands, use_cumulative=False)
    assert on.students[s].lines[0].cumulative == Decimal("60.00")
    assert off.students[s].lines[0].cumulative is None
    assert off.students[s].average == Decimal("80.00")


def test_historical_result_validates_and_voids() -> None:
    r = HistoricalResult.record(
        tenant_id=uuid4(),
        student_id=uuid4(),
        school_name=" Old  School ",
        session_label="2024/2025",
        term_label="",
        level_label="JSS 2",
        lines=[("English", "65", "b")],
        average=None,
        note="",
        by=uuid4(),
        now=NOW,
    )
    assert r.school_name == "Old School"
    assert r.lines[0].score == Decimal("65.00")
    assert r.lines[0].grade == "B"
    with pytest.raises(ValidationFailed):
        HistoricalResult.record(
            tenant_id=uuid4(),
            student_id=uuid4(),
            school_name="X",
            session_label="2024",
            term_label="",
            level_label="P1",
            lines=[],
            average=None,
            note="",
            by=uuid4(),
            now=NOW,
        )
    with pytest.raises(ValidationFailed):
        HistoricalResult.record(
            tenant_id=uuid4(),
            student_id=uuid4(),
            school_name="X",
            session_label="2024",
            term_label="",
            level_label="P1",
            lines=[("Maths", "abc", None)],
            average=None,
            note="",
            by=uuid4(),
            now=NOW,
        )
    r.void(by=uuid4(), reason="Wrong student", now=NOW)
    assert r.voided
    with pytest.raises(InvalidStateTransition):
        r.void(by=uuid4(), reason="Again", now=NOW)
