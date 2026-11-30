"""Which students need attention, and why, in plain words.

Every flag is a rule a teacher can check for themselves; nothing here is a prediction.

Attendance (this term so far, excused days left out):
- Attended under 75% of marked days: high. Under 90%: medium. Needs ten marked days first.
- Three or more unexcused absences in the last two weeks: medium.

Results (the latest released report card, and the one before it):
- Average in the lowest band of the school's grading scale (the fail band): high.
- Three or more subjects in the fail band: high. One or two: medium.
- Average down ten points or more from the card before: medium.

A student is high when any flag is high or three flags are medium, otherwise medium when any flag
is medium. Students with no flags aren't listed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from uuid import UUID

MIN_MARKED_DAYS = 10
LOW_ATTENDANCE = Decimal("0.75")
WATCH_ATTENDANCE = Decimal("0.90")
RECENT_ABSENCES = 3
FAILING_SUBJECTS_HIGH = 3
DROP_POINTS = Decimal("10")


class Level(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"


class Area(StrEnum):
    ATTENDANCE = "attendance"
    RESULTS = "results"


@dataclass(frozen=True, slots=True)
class Days:
    present: int = 0
    late: int = 0
    absent: int = 0
    excused: int = 0

    @property
    def counted(self) -> int:
        return self.present + self.late + self.absent

    @property
    def rate(self) -> Decimal | None:
        if self.counted == 0:
            return None
        return Decimal(self.present + self.late) / Decimal(self.counted)


@dataclass(frozen=True, slots=True)
class CardSummary:
    """What a released report card says, reduced to what the rules need."""

    term_name: str
    average: Decimal | None
    #: The pass mark: scores below it are in the fail band.
    fail_below: Decimal
    #: Subject name and score for each subject in the fail band.
    failing: tuple[tuple[str, Decimal], ...] = ()


@dataclass(frozen=True, slots=True)
class StudentFacts:
    student_id: UUID
    term: Days
    recent: Days
    latest: CardSummary | None = None
    previous: CardSummary | None = None


@dataclass(frozen=True, slots=True)
class Flag:
    area: Area
    level: Level
    reason: str


@dataclass(frozen=True, slots=True)
class Assessment:
    student_id: UUID
    level: Level
    flags: list[Flag] = field(default_factory=list)

    @property
    def weight(self) -> int:
        return sum(3 if f.level is Level.HIGH else 1 for f in self.flags)


def _pct(value: Decimal) -> str:
    return f"{(value * 100).quantize(Decimal('1'))}%"


def _pts(value: Decimal) -> str:
    return f"{value.quantize(Decimal('0.1'))}"


def flags_for(facts: StudentFacts) -> list[Flag]:
    out: list[Flag] = []
    rate = facts.term.rate
    if rate is not None and facts.term.counted >= MIN_MARKED_DAYS and rate < WATCH_ATTENDANCE:
        out.append(
            Flag(
                Area.ATTENDANCE,
                Level.HIGH if rate < LOW_ATTENDANCE else Level.MEDIUM,
                f"Attended {_pct(rate)} of school days this term "
                f"({facts.term.absent} absent of {facts.term.counted})",
            )
        )
    if facts.recent.absent >= RECENT_ABSENCES:
        out.append(
            Flag(
                Area.ATTENDANCE,
                Level.MEDIUM,
                f"Absent {facts.recent.absent} days in the last two weeks",
            )
        )
    latest = facts.latest
    if latest is not None:
        if latest.average is not None and latest.average < latest.fail_below:
            out.append(
                Flag(
                    Area.RESULTS,
                    Level.HIGH,
                    f"Average of {_pts(latest.average)} in {latest.term_name}, "
                    f"below the pass mark of {_pts(latest.fail_below)}",
                )
            )
        if latest.failing:
            names = ", ".join(name for name, _ in latest.failing[:5])
            more = len(latest.failing) - 5
            count = len(latest.failing)
            out.append(
                Flag(
                    Area.RESULTS,
                    Level.HIGH if count >= FAILING_SUBJECTS_HIGH else Level.MEDIUM,
                    f"Failed {count} subject{'s' if count > 1 else ''} in {latest.term_name}: "
                    f"{names}{f' and {more} more' if more > 0 else ''}",
                )
            )
        previous = facts.previous
        if (
            previous is not None
            and previous.average is not None
            and latest.average is not None
            and previous.average - latest.average >= DROP_POINTS
        ):
            out.append(
                Flag(
                    Area.RESULTS,
                    Level.MEDIUM,
                    f"Average fell {_pts(previous.average - latest.average)} points, from "
                    f"{_pts(previous.average)} in {previous.term_name} to "
                    f"{_pts(latest.average)} in {latest.term_name}",
                )
            )
    return out


def assess(facts: StudentFacts) -> Assessment | None:
    flags = flags_for(facts)
    if not flags:
        return None
    high = any(f.level is Level.HIGH for f in flags) or len(flags) >= 3
    return Assessment(
        student_id=facts.student_id, level=Level.HIGH if high else Level.MEDIUM, flags=flags
    )


def rank(assessments: list[Assessment]) -> list[Assessment]:
    """Most concerning first; ties keep the given order (callers pass students by name)."""
    return sorted(assessments, key=lambda a: (a.level is not Level.HIGH, -a.weight))


def fail_cutoff(scale: list[tuple[Decimal, Decimal]]) -> Decimal | None:
    """The pass mark implied by a grading scale of (min, max) bands: the lowest band is the fail
    band, so the pass mark is the next band's minimum. None for a scale with one band."""
    bands = sorted(scale)
    if len(bands) < 2:
        return None
    return bands[1][0]
