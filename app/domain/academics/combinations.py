"""Subject combinations and the electives each student takes.

Senior secondary students in Nigeria follow a combination (Science, Arts, Commercial, Technical)
plus a few free electives. A combination names subjects by code, not by id, because each level has
its own subjects: "PHY" means SS1 Physics in an SS1 class and SS3 Physics in an SS3 class. So one
"Science" combination serves every senior level, and it follows a student when they are promoted.

Core subjects are taken by everyone in a class. An elective is taken only by the students who
chose it, and that choice drives their score sheets, report cards, timetable and exams.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from app.domain.academics.structure import Subject, normalise_code
from app.domain.shared.entity import Entity
from app.domain.shared.errors import ValidationFailed
from app.domain.shared.ids import new_id

MAX_COMBINATION_SUBJECTS = 15
MAX_COMBINATIONS = 30


def _name(value: str) -> str:
    clean = " ".join(value.split())
    if not 1 <= len(clean) <= 60:
        raise ValidationFailed("Enter a name of up to 60 characters.", details={"field": "name"})
    return clean


def subject_codes(codes: Iterable[str]) -> frozenset[str]:
    clean = frozenset(normalise_code(c, "subject_codes") for c in codes)
    if not clean:
        raise ValidationFailed(
            "Pick at least one subject.", details={"field": "subject_codes"}, code="no_subjects"
        )
    if len(clean) > MAX_COMBINATION_SUBJECTS:
        raise ValidationFailed(
            f"A combination has at most {MAX_COMBINATION_SUBJECTS} subjects.",
            details={"field": "subject_codes"},
        )
    return clean


@dataclass(kw_only=True, eq=False)
class Combination(Entity):
    tenant_id: UUID
    name: str
    description: str
    subject_codes: frozenset[str]
    active: bool = True
    created_at: datetime

    @classmethod
    def create(
        cls,
        *,
        tenant_id: UUID,
        name: str,
        description: str,
        codes: Iterable[str],
        now: datetime,
    ) -> Combination:
        return cls(
            id=new_id(),
            tenant_id=tenant_id,
            name=_name(name),
            description=description.strip()[:500],
            subject_codes=subject_codes(codes),
            created_at=now,
        )

    def update(
        self,
        *,
        name: str | None,
        description: str | None,
        codes: Iterable[str] | None,
    ) -> None:
        if name is not None:
            self.name = _name(name)
        if description is not None:
            self.description = description.strip()[:500]
        if codes is not None:
            self.subject_codes = subject_codes(codes)


def electives_of(subjects: Iterable[Subject]) -> dict[UUID, Subject]:
    return {s.id: s for s in subjects if s.elective and s.active}


def resolve(combination: Combination | None, electives: Mapping[UUID, Subject]) -> set[UUID]:
    """The class's electives that the combination names. Codes the level lacks are skipped."""
    if combination is None:
        return set()
    return {s.id for s in electives.values() if s.code in combination.subject_codes}


def check_extra(chosen: Iterable[UUID], electives: Mapping[UUID, Subject]) -> set[UUID]:
    picked = set(chosen)
    stray = picked - set(electives)
    if stray:
        raise ValidationFailed(
            "Pick electives this class offers.",
            details={"field": "subject_ids", "subject_ids": sorted(str(s) for s in stray)},
            code="not_a_class_elective",
        )
    return picked


def takers(subject: Subject, roster: Iterable[UUID], choosers: set[UUID]) -> set[UUID]:
    """Who on the roster takes the subject: everyone for a core subject, choosers for electives."""
    on_roster = set(roster)
    return on_roster & choosers if subject.elective else on_roster


__all__ = [
    "MAX_COMBINATIONS",
    "MAX_COMBINATION_SUBJECTS",
    "Combination",
    "check_extra",
    "electives_of",
    "resolve",
    "subject_codes",
    "takers",
]
