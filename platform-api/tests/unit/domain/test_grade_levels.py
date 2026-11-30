"""Levels: presets, narrowing and grouping at sign-up, order and the next level."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from app.domain.academics.grade_levels import (
    DEFAULT_PRESET,
    PRESETS,
    GradeLevel,
    Preset,
    Stage,
    check_code,
    check_grouping,
    is_final,
    next_grade,
    parse_preset,
    plan_from_preset,
)
from app.domain.academics.structure import (
    AcademicSession,
    Term,
    default_term_name,
    number_terms,
)
from app.domain.shared.errors import ValidationFailed

NOW = datetime(2026, 11, 30, tzinfo=UTC)


def test_the_default_is_the_nigerian_list() -> None:
    assert DEFAULT_PRESET is Preset.NIGERIA
    codes = [g.code for g in PRESETS[Preset.NIGERIA].grades]
    assert codes[:3] == ["creche", "n1", "n2"]
    assert codes[3:9] == [f"p{n}" for n in range(1, 7)]
    assert codes[9:] == ["jss1", "jss2", "jss3", "ss1", "ss2", "ss3"]
    assert PRESETS[Preset.NIGERIA].period_kind == "term"


@pytest.mark.parametrize("preset", list(Preset))
def test_every_preset_groups_every_level_once(preset: Preset) -> None:
    spec = PRESETS[preset]
    codes = {g.code for g in spec.grades}
    assert len(codes) == len(spec.grades)
    check_grouping([set(m) for _, m in spec.sections], codes)
    for g in spec.grades:
        check_code(g.code)


def test_a_primary_school_narrows_the_list() -> None:
    grades, groups = plan_from_preset(
        Preset.NIGERIA, offered=["p1", "p2", "p3", "p4", "p5", "p6"], sections=None
    )
    assert [g.code for g in grades] == ["p1", "p2", "p3", "p4", "p5", "p6"]
    assert groups == [("Primary", ["p1", "p2", "p3", "p4", "p5", "p6"])]
    _, groups = plan_from_preset(Preset.NIGERIA, offered=["n1", "p1", "jss1"], sections=None)
    assert groups == [("Nursery and Primary", ["n1", "p1"]), ("Junior Secondary", ["jss1"])]


def test_a_school_can_group_its_own_way() -> None:
    _, groups = plan_from_preset(
        Preset.NIGERIA,
        offered=["jss1", "jss2", "jss3", "ss1", "ss2", "ss3"],
        sections=[
            ("Junior Secondary", ["jss1", "jss2", "jss3"]),
            ("Senior", ["ss1", "ss2", "ss3"]),
        ],
    )
    assert [name for name, _ in groups] == ["Junior Secondary", "Senior"]


@pytest.mark.parametrize(
    ("offered", "sections", "code"),
    [
        (["p1"], [("A", ["p1"]), ("B", ["p1"])], "grade_in_two_sections"),
        (["p1"], [("A", ["p1", "p2"])], "grade_not_offered"),
        (["p1", "p2"], [("A", ["p1"])], "grade_without_section"),
        (["p1"], [("A", [])], "empty_section"),
    ],
)
def test_bad_groupings_are_refused(
    offered: list[str], sections: list[tuple[str, list[str]]], code: str
) -> None:
    with pytest.raises(ValidationFailed) as err:
        plan_from_preset(Preset.NIGERIA, offered=offered, sections=sections)
    assert err.value.code == code


def test_levels_outside_the_preset_and_unknown_presets_are_refused() -> None:
    with pytest.raises(ValidationFailed):
        plan_from_preset(Preset.NIGERIA, offered=["g7"], sections=None)
    with pytest.raises(ValidationFailed):
        parse_preset("mars")
    with pytest.raises(ValidationFailed):
        check_code("JSS 1!")


def _level(code: str, ordinal: int, *, active: bool = True) -> GradeLevel:
    return GradeLevel(
        tenant_id=uuid4(),
        code=code,
        name=code.upper(),
        ordinal=ordinal,
        stage=Stage.LOWER_SECONDARY,
        section_id=uuid4(),
        active=active,
        created_at=NOW,
    )


def test_next_level_follows_order_and_skips_retired_ones() -> None:
    levels = [_level("jss3", 3), _level("jss1", 1), _level("old", 2, active=False)]
    assert next_grade(levels, "jss1") is levels[0]
    assert next_grade(levels, "jss3") is None
    assert next_grade(levels, "nope") is None
    assert is_final(levels, "jss3")
    assert not is_final(levels, "jss1")


def test_terms_are_numbered_and_named_by_date() -> None:
    session = AcademicSession.create(
        tenant_id=uuid4(),
        name="2026/2027",
        starts_on=datetime(2026, 9, 1).date(),
        ends_on=datetime(2027, 7, 31).date(),
        now=NOW,
    )
    second = Term.create(
        session=session,
        name=None,
        starts_on=datetime(2027, 1, 5).date(),
        ends_on=datetime(2027, 4, 1).date(),
    )
    named = Term.create(
        session=session,
        name="Harmattan Term",
        starts_on=datetime(2026, 9, 8).date(),
        ends_on=datetime(2026, 12, 15).date(),
    )
    number_terms([second])
    assert (second.number, second.name) == (1, "First Term")
    number_terms([second, named])
    assert (named.number, named.name) == (1, "Harmattan Term")
    assert (second.number, second.name) == (2, "Second Term")
    assert default_term_name(7) == "Term 7"
