"""Sections: how a school groups its levels under academic heads.

Each level (see ``grade_levels``) belongs to exactly one section, and each section has its own
heads, teachers, classes and students. Common arrangements in Nigerian schools:

- "Nursery and Primary" under a head teacher, and "Secondary" under a principal.
- Nursery standing on its own, primary, junior and senior secondary: four sections.
- A single-stage school (only primary, or only secondary): one section.

Classes and subjects carry a level, so they belong to the section that holds that level. When a
school re-arranges its sections, classes, subjects and students follow their level
automatically; only staff assignments need a decision.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from app.domain.academics.grade_levels import Stage
from app.domain.shared.entity import Entity
from app.domain.shared.errors import PermissionDenied, ValidationFailed
from app.domain.shared.ids import new_id

_SLUG = re.compile(r"[^a-z0-9]+")


def code_from_name(name: str) -> str:
    """'Nursery and Primary' -> 'nursery_and_primary' (at most 40 characters)."""
    slug = _SLUG.sub("_", name.lower()).strip("_")[:40].strip("_")
    return slug or "section"


class SectionFeature(StrEnum):
    """Activities a section can switch on or off on its own."""

    ATTENDANCE = "attendance"
    GRADEBOOK = "gradebook"
    REPORT_CARDS = "report_cards"
    CLINIC = "clinic"
    GATE = "gate"
    TRANSPORT = "transport"
    BOARDING = "boarding"
    CBT = "cbt"
    AI_TUTOR = "ai_tutor"


FEATURE_NAMES = {
    SectionFeature.ATTENDANCE: "Attendance",
    SectionFeature.GRADEBOOK: "Gradebook",
    SectionFeature.REPORT_CARDS: "Report cards",
    SectionFeature.CLINIC: "Clinic",
    SectionFeature.GATE: "Gate and pickup",
    SectionFeature.TRANSPORT: "Transport",
    SectionFeature.BOARDING: "Boarding",
    SectionFeature.CBT: "Computer-based tests",
    SectionFeature.AI_TUTOR: "AI tutor",
}


def default_features(stages: Iterable[Stage]) -> frozenset[SectionFeature]:
    """Everything on, except boarding, which starts on only where there is secondary, and the AI
    tutor, which starts off in an early-years-only section."""
    chosen = set(stages)
    features = set(SectionFeature)
    if not any(s.is_secondary for s in chosen):
        features.discard(SectionFeature.BOARDING)
    if chosen <= {Stage.EARLY_CHILDHOOD}:
        features.discard(SectionFeature.AI_TUTOR)
    return frozenset(features)


def parse_features(values: Iterable[str]) -> frozenset[SectionFeature]:
    try:
        return frozenset(SectionFeature(v) for v in values)
    except ValueError as exc:
        raise ValidationFailed("Unknown feature.", details={"field": "features"}) from exc


@dataclass(kw_only=True, eq=False)
class Section(Entity):
    """A group of levels. ``levels`` holds level codes and ``stages`` the stages they cover,
    both filled from the school's level list by the repository."""

    tenant_id: UUID
    name: str
    code: str
    created_at: datetime
    levels: frozenset[str] = frozenset()
    stages: frozenset[Stage] = frozenset()
    features: frozenset[SectionFeature] = frozenset()

    @classmethod
    def create(
        cls, *, tenant_id: UUID, name: str, stages: Iterable[Stage], now: datetime
    ) -> Section:
        clean = _name(name)
        chosen = frozenset(stages)
        return cls(
            id=new_id(),
            tenant_id=tenant_id,
            name=clean,
            code=code_from_name(clean),
            created_at=now,
            stages=chosen,
            features=default_features(chosen),
        )

    def rename(self, name: str) -> None:
        self.name = _name(name)
        self.code = code_from_name(self.name)

    def offers(self, feature: SectionFeature) -> bool:
        return feature in self.features

    def set_features(self, features: Iterable[SectionFeature]) -> None:
        self.features = frozenset(features)

    @property
    def has_secondary(self) -> bool:
        return any(s.is_secondary for s in self.stages)

    @property
    def has_basic(self) -> bool:
        """Early years or primary: the levels a head teacher leads."""
        return bool(self.stages & {Stage.EARLY_CHILDHOOD, Stage.PRIMARY})


def _name(value: str) -> str:
    clean = " ".join(value.split())
    if not 1 <= len(clean) <= 60:
        raise ValidationFailed(
            "Enter a section name of up to 60 characters.", details={"field": "name"}
        )
    return clean


@dataclass(frozen=True, slots=True)
class SectionScope:
    """The part of the school a person's academic work covers.

    Whole-school leaders (director, school admin, IT admin) cover every level. Section staff
    cover the levels of the sections they are assigned to, and nothing else.
    """

    whole_school: bool
    section_ids: frozenset[UUID]
    levels: frozenset[str]

    @classmethod
    def everything(cls) -> SectionScope:
        return cls(whole_school=True, section_ids=frozenset(), levels=frozenset())

    def covers(self, level: str) -> bool:
        return self.whole_school or level in self.levels

    def require(self, level: str) -> None:
        if not self.covers(level):
            raise PermissionDenied(
                "This belongs to another section of the school.", code="other_section"
            )

    def level_filter(self) -> frozenset[str] | None:
        """None means no filter (whole school)."""
        return None if self.whole_school else self.levels
