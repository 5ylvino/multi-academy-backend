"""Grade levels: the ordered years a school teaches, from early childhood to the final year.

Every school keeps its own list: the Nigerian default (Creche, Nursery 1-2, Primary 1-6, JSS 1-3,
SS 1-3), a British- or American-curriculum list, or anything else. Each grade level has:

- a short ``code`` that never changes once used (``k``, ``g7``, ``jss1``),
- a display ``name`` and an ``ordinal`` that orders the list (promotion moves a student to the
  next ordinal),
- a ``stage`` from UNESCO's ISCED 2011 levels 0-3, so features can reason about age bands
  without knowing any country's names,
- the ``section`` (division) of the school it belongs to.

Presets fill a new school's list in one step; schools then edit freely.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from app.domain.shared.errors import ValidationFailed
from app.domain.shared.levels import LEVEL_CODE, MAX_LEVELS

MAX_GRADE_LEVELS = MAX_LEVELS


class Stage(StrEnum):
    """ISCED 2011 levels 0-3."""

    EARLY_CHILDHOOD = "early_childhood"  # ISCED 0: pre-K, nursery, reception
    PRIMARY = "primary"  # ISCED 1: elementary, primary
    LOWER_SECONDARY = "lower_secondary"  # ISCED 2: middle school, junior secondary
    UPPER_SECONDARY = "upper_secondary"  # ISCED 3: high school, senior secondary, sixth form

    @property
    def is_secondary(self) -> bool:
        return self in (Stage.LOWER_SECONDARY, Stage.UPPER_SECONDARY)


def check_code(value: str, field_name: str = "code") -> str:
    code = value.strip().lower()
    if not LEVEL_CODE.match(code):
        raise ValidationFailed(
            "Level codes are 1-16 lowercase letters, digits, hyphens or underscores.",
            details={"field": field_name},
        )
    return code


def check_name(value: str, field_name: str = "name") -> str:
    name = " ".join(value.split())
    if not 1 <= len(name) <= 60:
        raise ValidationFailed(
            "Enter a grade name of up to 60 characters.", details={"field": field_name}
        )
    return name


@dataclass(kw_only=True, eq=False)
class GradeLevel:
    tenant_id: UUID
    code: str
    name: str
    ordinal: int
    stage: Stage
    section_id: UUID
    active: bool = True
    created_at: datetime

    @classmethod
    def create(
        cls,
        *,
        tenant_id: UUID,
        code: str,
        name: str,
        ordinal: int,
        stage: Stage,
        section_id: UUID,
        now: datetime,
    ) -> GradeLevel:
        return cls(
            tenant_id=tenant_id,
            code=check_code(code),
            name=check_name(name),
            ordinal=ordinal,
            stage=stage,
            section_id=section_id,
            created_at=now,
        )


def ordered(levels: Iterable[GradeLevel]) -> list[GradeLevel]:
    return sorted(levels, key=lambda g: g.ordinal)


def next_grade(levels: Iterable[GradeLevel], code: str) -> GradeLevel | None:
    """The active grade after ``code``, or None for the final grade."""
    active = [g for g in ordered(levels) if g.active]
    codes = [g.code for g in active]
    if code not in codes:
        return None
    i = codes.index(code)
    return active[i + 1] if i + 1 < len(active) else None


def is_final(levels: Iterable[GradeLevel], code: str) -> bool:
    active = [g for g in ordered(levels) if g.active]
    return bool(active) and active[-1].code == code


# ---- presets -----------------------------------------------------------------------------


class Preset(StrEnum):
    NIGERIA = "nigeria"  # the default
    BRITISH = "british"
    AMERICAN = "american"


DEFAULT_PRESET = Preset.NIGERIA


@dataclass(frozen=True, slots=True)
class GradeSpec:
    code: str
    name: str
    stage: Stage


@dataclass(frozen=True, slots=True)
class PresetSpec:
    grades: tuple[GradeSpec, ...]
    #: Default sections: name and the grade codes they hold, youngest first.
    sections: tuple[tuple[str, tuple[str, ...]], ...]
    #: The usual name of a teaching period in the preset's schools.
    period_kind: str
    #: What a section is called when the school teaches only one stage of a preset group
    #: (a primary-only school gets "Primary", not "Nursery and Primary").
    stage_names: dict[Stage, str]


_E, _P, _L, _U = (
    Stage.EARLY_CHILDHOOD,
    Stage.PRIMARY,
    Stage.LOWER_SECONDARY,
    Stage.UPPER_SECONDARY,
)


def _us() -> PresetSpec:
    grades = [GradeSpec("pk", "Pre-K", _E), GradeSpec("k", "Kindergarten", _E)]
    grades += [GradeSpec(f"g{n}", f"Grade {n}", _P) for n in range(1, 6)]
    grades += [GradeSpec(f"g{n}", f"Grade {n}", _L) for n in range(6, 9)]
    grades += [GradeSpec(f"g{n}", f"Grade {n}", _U) for n in range(9, 13)]
    return PresetSpec(
        grades=tuple(grades),
        sections=(
            ("Elementary School", ("pk", "k", "g1", "g2", "g3", "g4", "g5")),
            ("Middle School", ("g6", "g7", "g8")),
            ("High School", ("g9", "g10", "g11", "g12")),
        ),
        period_kind="semester",
        stage_names={
            _E: "Early Childhood",
            _P: "Elementary School",
            _L: "Middle School",
            _U: "High School",
        },
    )


def _nigeria() -> PresetSpec:
    grades = [
        GradeSpec("creche", "Creche", _E),
        GradeSpec("n1", "Nursery 1", _E),
        GradeSpec("n2", "Nursery 2", _E),
    ]
    grades += [GradeSpec(f"p{n}", f"Primary {n}", _P) for n in range(1, 7)]
    grades += [GradeSpec(f"jss{n}", f"JSS {n}", _L) for n in range(1, 4)]
    grades += [GradeSpec(f"ss{n}", f"SS {n}", _U) for n in range(1, 4)]
    return PresetSpec(
        grades=tuple(grades),
        sections=(
            ("Nursery and Primary", ("creche", "n1", "n2", "p1", "p2", "p3", "p4", "p5", "p6")),
            ("Secondary", ("jss1", "jss2", "jss3", "ss1", "ss2", "ss3")),
        ),
        period_kind="term",
        stage_names={_E: "Nursery", _P: "Primary", _L: "Junior Secondary", _U: "Senior Secondary"},
    )


def _uk() -> PresetSpec:
    grades = [GradeSpec("nursery", "Nursery", _E), GradeSpec("rec", "Reception", _E)]
    grades += [GradeSpec(f"y{n}", f"Year {n}", _P) for n in range(1, 7)]
    grades += [GradeSpec(f"y{n}", f"Year {n}", _L) for n in range(7, 10)]
    grades += [GradeSpec(f"y{n}", f"Year {n}", _U) for n in range(10, 14)]
    return PresetSpec(
        grades=tuple(grades),
        sections=(
            ("Primary", ("nursery", "rec", "y1", "y2", "y3", "y4", "y5", "y6")),
            ("Secondary", ("y7", "y8", "y9", "y10", "y11")),
            ("Sixth Form", ("y12", "y13")),
        ),
        period_kind="term",
        stage_names={_E: "Early Years", _P: "Primary", _L: "Secondary", _U: "Secondary"},
    )


PRESETS: dict[Preset, PresetSpec] = {
    Preset.NIGERIA: _nigeria(),
    Preset.BRITISH: _uk(),
    Preset.AMERICAN: _us(),
}


def parse_preset(value: str) -> Preset:
    try:
        return Preset(value)
    except ValueError as exc:
        raise ValidationFailed(
            "Pick a school structure: nigeria, british or american.", details={"field": "structure"}
        ) from exc


def plan_from_preset(
    preset: Preset,
    *,
    offered: Sequence[str] | None,
    sections: Sequence[tuple[str, Sequence[str]]] | None,
) -> tuple[list[GradeSpec], list[tuple[str, list[str]]]]:
    """The grades a new school offers and how they group into sections.

    ``offered`` narrows the preset (an elementary-only school picks ``pk``-``g5``); ``sections``
    replaces the preset's grouping. Every offered grade ends up in exactly one section.
    """
    spec = PRESETS[preset]
    by_code = {g.code: g for g in spec.grades}
    if offered:
        wanted = [check_code(c, "grades") for c in offered]
        unknown = sorted(set(wanted) - by_code.keys())
        if unknown:
            raise ValidationFailed(
                "Pick grades from the chosen structure.",
                details={"field": "grades", "unknown": unknown},
            )
        chosen = set(wanted)
        grades = [g for g in spec.grades if g.code in chosen]
    else:
        grades = list(spec.grades)
    codes = [g.code for g in grades]
    if sections:
        groups = [
            (name, [check_code(c, "sections") for c in members]) for name, members in sections
        ]
    else:
        stage_of = {g.code: g.stage for g in spec.grades}
        groups = []
        for name, members in spec.sections:
            kept = [c for c in members if c in set(codes)]
            if not kept:
                continue
            spans = {stage_of[c] for c in members}
            stages = {stage_of[c] for c in kept}
            if len(spans) > 1 and len(stages) == 1:
                name = spec.stage_names[stages.pop()]
            groups.append((name, kept))
    check_grouping([set(m) for _, m in groups], set(codes))
    return grades, groups


def check_grouping(groups: Sequence[set[str]], offered: set[str]) -> None:
    """Every offered grade is in exactly one section, and no section is empty."""
    if not groups:
        raise ValidationFailed("Add at least one section.", code="no_sections")
    seen: set[str] = set()
    for group in groups:
        if not group:
            raise ValidationFailed("Each section needs at least one grade.", code="empty_section")
        twice = seen & group
        if twice:
            raise ValidationFailed(
                "A grade can be in only one section.",
                details={"grades": sorted(twice)},
                code="grade_in_two_sections",
            )
        seen |= group
    extra = seen - offered
    if extra:
        raise ValidationFailed(
            "Your school doesn't teach these grades.",
            details={"grades": sorted(extra)},
            code="grade_not_offered",
        )
    missing = offered - seen
    if missing:
        raise ValidationFailed(
            "Put every grade in a section.",
            details={"grades": sorted(missing)},
            code="grade_without_section",
        )
