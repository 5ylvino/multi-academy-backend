"""Ranking teachers for a learner, subject and topic, with the reasons in plain words.

Signals, strongest first:

- Teaches this subject to the learner's own class: they know the syllabus and the learner.
- Teaches this subject at the learner's level.
- Specialisations that match the topic or subject.
- Effectiveness: how their classes' approved results in the subject compare with other classes
  of the same subject in the same terms (in points out of 100).
- Families' ratings of their tutoring sessions (once there are at least three).
- Listed as a tutor and taking bookings.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from uuid import UUID

MIN_RATINGS = 3
_WORD = re.compile(r"[a-z0-9]+")
_STOP = frozenset({"and", "of", "the", "in", "to", "a", "an", "for", "with", "on"})


@dataclass(frozen=True, slots=True)
class TeacherSignals:
    user_id: UUID
    name: str
    teaches_learner_class: bool = False
    teaches_subject_at_level: bool = False
    specialisations: tuple[str, ...] = ()
    #: Points above (+) or below (-) other classes, or None with nothing to compare.
    effectiveness: float | None = None
    result_sheets: int = 0
    rating_average: float | None = None
    ratings: int = 0
    listed: bool = False
    fee_minor: int | None = None
    headline: str | None = None


@dataclass(frozen=True, slots=True)
class Recommendation:
    signals: TeacherSignals
    score: float
    reasons: list[str] = field(default_factory=list)


def _words(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.casefold()) if w not in _STOP and len(w) > 2}


def matching_specialisations(
    specialisations: tuple[str, ...], subject: str, topic: str
) -> list[str]:
    wanted = _words(topic) | _words(subject)
    return [s for s in specialisations if _words(s) & wanted]


def score(s: TeacherSignals, *, subject: str, topic: str) -> Recommendation:
    points = 0.0
    reasons: list[str] = []
    if s.teaches_learner_class:
        points += 30
        reasons.append(f"Teaches {subject} to your class")
    elif s.teaches_subject_at_level:
        points += 20
        reasons.append(f"Teaches {subject} at your level")
    matches = matching_specialisations(s.specialisations, subject, topic)
    if matches:
        points += 15
        reasons.append("Specialises in " + ", ".join(matches[:3]))
    if s.effectiveness is not None and s.result_sheets:
        clipped = max(-15.0, min(15.0, s.effectiveness))
        points += (clipped + 15.0) / 30.0 * 25.0
        if s.effectiveness >= 3:
            reasons.append(
                f"Classes score {s.effectiveness:.0f} points above the school average in {subject}"
            )
    if s.rating_average is not None and s.ratings >= MIN_RATINGS:
        points += max(0.0, (s.rating_average - 3.0) * 5.0)
        reasons.append(f"Rated {s.rating_average:.1f} out of 5 by {s.ratings} families")
    if s.listed:
        points += 10
        reasons.append("Taking tutoring bookings")
    return Recommendation(signals=s, score=round(points, 1), reasons=reasons)


def rank(
    candidates: list[TeacherSignals], *, subject: str, topic: str, limit: int = 5
) -> list[Recommendation]:
    scored = [score(c, subject=subject, topic=topic) for c in candidates]
    relevant = [r for r in scored if r.signals.teaches_subject_at_level or r.signals.listed]
    relevant.sort(key=lambda r: (-r.score, r.signals.name.casefold(), str(r.signals.user_id)))
    return relevant[:limit]
