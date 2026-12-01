"""Each school's results rules, and the affective and psychomotor traits its report cards rate.

Nigerian report cards carry the same outcomes everywhere (term totals, a cumulative average in
later terms, positions) but schools differ on the details, so each rule is a setting with the
common default. The traits are those of the national report card format: character traits
(affective) and practical skills (psychomotor), rated 1 to 5 by the class teacher.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, replace
from decimal import Decimal
from enum import StrEnum

from app.domain.shared.errors import ValidationFailed

DEFAULT_PASS_MARK = Decimal("40.00")


@dataclass(frozen=True, slots=True)
class ResultsPolicy:
    #: Later terms grade a subject on the average of this and earlier terms' totals.
    cumulative: bool = True
    #: Print the student's overall position in class.
    class_positions: bool = True
    #: Print the student's position in each subject.
    subject_positions: bool = True
    #: The session average a student needs to be suggested for promotion.
    pass_mark: Decimal = DEFAULT_PASS_MARK

    def changed(
        self,
        *,
        cumulative: bool | None = None,
        class_positions: bool | None = None,
        subject_positions: bool | None = None,
        pass_mark: Decimal | None = None,
    ) -> ResultsPolicy:
        if pass_mark is not None and not Decimal(0) <= pass_mark <= Decimal(100):
            raise ValidationFailed(
                "The pass mark is between 0 and 100.", details={"field": "pass_mark"}
            )
        return replace(
            self,
            cumulative=self.cumulative if cumulative is None else cumulative,
            class_positions=self.class_positions if class_positions is None else class_positions,
            subject_positions=self.subject_positions
            if subject_positions is None
            else subject_positions,
            pass_mark=self.pass_mark if pass_mark is None else pass_mark.quantize(Decimal("0.01")),
        )


# ---- ratings ------------------------------------------------------------------------------


class TraitDomain(StrEnum):
    AFFECTIVE = "affective"
    PSYCHOMOTOR = "psychomotor"


RATINGS = {5: "Excellent", 4: "Very good", 3: "Good", 2: "Fair", 1: "Poor"}
MAX_TRAITS_PER_DOMAIN = 15
_TRAIT_CODE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")


@dataclass(frozen=True, slots=True)
class Trait:
    code: str
    name: str
    domain: TraitDomain
    ordinal: int
    active: bool = True


def _defaults(domain: TraitDomain, names: tuple[str, ...]) -> list[Trait]:
    return [
        Trait(
            code=re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_"),
            name=name,
            domain=domain,
            ordinal=i,
        )
        for i, name in enumerate(names, start=1)
    ]


DEFAULT_TRAITS: tuple[Trait, ...] = (
    *_defaults(
        TraitDomain.AFFECTIVE,
        (
            "Punctuality",
            "Attendance",
            "Neatness",
            "Politeness",
            "Honesty",
            "Self-control",
            "Relationship with others",
            "Attentiveness",
            "Perseverance",
        ),
    ),
    *_defaults(
        TraitDomain.PSYCHOMOTOR,
        (
            "Handwriting",
            "Verbal fluency",
            "Games and sports",
            "Handling of tools",
            "Drawing and painting",
            "Musical skills",
            "Crafts",
        ),
    ),
)


def check_rating(value: int, field: str = "rating") -> int:
    if value not in RATINGS:
        raise ValidationFailed("Rate from 1 (poor) to 5 (excellent).", details={"field": field})
    return value


def plan_traits(
    current: Iterable[Trait], wanted: list[tuple[str, str, TraitDomain]]
) -> list[Trait]:
    """The school's new trait list from ``(code, name, domain)`` in display order.

    Traits left out are retired (kept for released cards and earlier ratings), never deleted.
    A code keeps its domain once used.
    """
    existing = {t.code: t for t in current}
    seen: set[str] = set()
    counts = dict.fromkeys(TraitDomain, 0)
    out: list[Trait] = []
    for i, (code, name, domain) in enumerate(wanted):
        field = f"traits[{i}]"
        if not _TRAIT_CODE.match(code):
            raise ValidationFailed(
                "Codes are lower-case letters, digits and underscores.",
                details={"field": f"{field}.code"},
            )
        if code in seen:
            raise ValidationFailed(
                "Each trait appears once.",
                details={"field": f"{field}.code"},
                code="duplicate_trait",
            )
        clean = " ".join(name.split())
        if not 1 <= len(clean) <= 60:
            raise ValidationFailed(
                "Enter a name of up to 60 characters.", details={"field": f"{field}.name"}
            )
        old = existing.get(code)
        if old is not None and old.domain is not domain:
            raise ValidationFailed(
                "A trait can't move between affective and psychomotor.",
                details={"field": f"{field}.domain"},
                code="trait_domain_fixed",
            )
        seen.add(code)
        counts[domain] += 1
        out.append(Trait(code=code, name=clean, domain=domain, ordinal=counts[domain]))
    for domain, n in counts.items():
        if n > MAX_TRAITS_PER_DOMAIN:
            raise ValidationFailed(
                f"Rate at most {MAX_TRAITS_PER_DOMAIN} {domain.value} traits.",
                details={"field": "traits"},
            )
    retired = [
        replace(t, active=False, ordinal=1000 + i)
        for i, t in enumerate(sorted(existing.values(), key=lambda t: t.code))
        if t.code not in seen
    ]
    return out + retired


__all__ = [
    "DEFAULT_PASS_MARK",
    "DEFAULT_TRAITS",
    "MAX_TRAITS_PER_DOMAIN",
    "RATINGS",
    "ResultsPolicy",
    "Trait",
    "TraitDomain",
    "check_rating",
    "plan_traits",
]
