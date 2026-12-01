"""Which students need attention, and why, in plain words.

Every flag is a rule a teacher can check for themselves; nothing here is a prediction.

The thresholds are the school's own (``Thresholds.for_school``): its low-attendance percentage
and absence run from the register settings, and its pass mark from the results settings. The
defaults below apply until a school changes them.

Attendance (this term so far, excused marks left out; with morning and afternoon registers each
session counts):
- Attended under the school's low-attendance rate (90%): medium; 15 points under it (75%): high.
  Needs ten marked days first.
- As many unexcused absences in the last two weeks as the school's absence run (3): medium.

Results (the latest released report card, and the one before it):
- Average below the school's pass mark: high.
- Three or more subjects in the fail band of the grading scale: high. One or two: medium.
- Average down ten points or more from the card before: medium.

This term so far (live score sheets, before this term's cards are released):
- Below the pass mark in a subject with at least 30 marks entered: medium; three or more such
  subjects: high.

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
HIGH_GAP = Decimal("0.15")
DEFAULT_PASS = Decimal("40")
MIN_LIVE_MARKS = 30


class Level(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"


class Area(StrEnum):
    ATTENDANCE = "attendance"
    RESULTS = "results"
    THIS_TERM = "this_term"


@dataclass(frozen=True, slots=True)
class Thresholds:
    watch_rate: Decimal = WATCH_ATTENDANCE
    low_rate: Decimal = LOW_ATTENDANCE
    #: Unexcused absences in two weeks that raise a flag; 0 turns the rule off.
    recent_absences: int = RECENT_ABSENCES
    #: The school's pass mark; None falls back to the card's fail band.
    pass_mark: Decimal | None = None
    #: Morning and afternoon registers: marks are sessions, not days.
    sessions: bool = False

    @classmethod
    def for_school(
        cls,
        *,
        low_attendance_percent: int,
        absence_run: int,
        pass_mark: Decimal,
        registers_per_day: int,
    ) -> Thresholds:
        watch = Decimal(low_attendance_percent) / 100
        return cls(
            watch_rate=watch,
            low_rate=max(watch - HIGH_GAP, Decimal(0)),
            recent_absences=absence_run,
            pass_mark=pass_mark,
            sessions=registers_per_day > 1,
        )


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
class LiveSubject:
    """A subject's marks entered so far this term."""

    name: str
    scored: Decimal
    out_of: int

    @property
    def percent(self) -> Decimal:
        return self.scored * 100 / self.out_of


@dataclass(frozen=True, slots=True)
class StudentFacts:
    student_id: UUID
    term: Days
    recent: Days
    latest: CardSummary | None = None
    previous: CardSummary | None = None
    live: tuple[LiveSubject, ...] = ()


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


def flags_for(facts: StudentFacts, rules: Thresholds | None = None) -> list[Flag]:
    rules = rules or Thresholds()
    unit = "register sessions" if rules.sessions else "school days"
    out: list[Flag] = []
    rate = facts.term.rate
    if rate is not None and facts.term.counted >= MIN_MARKED_DAYS and rate < rules.watch_rate:
        out.append(
            Flag(
                Area.ATTENDANCE,
                Level.HIGH if rate < rules.low_rate else Level.MEDIUM,
                f"Attended {_pct(rate)} of {unit} this term "
                f"({facts.term.absent} absent of {facts.term.counted})",
            )
        )
    if rules.recent_absences and facts.recent.absent >= rules.recent_absences:
        out.append(
            Flag(
                Area.ATTENDANCE,
                Level.MEDIUM,
                f"Absent {facts.recent.absent} {'sessions' if rules.sessions else 'days'} "
                "in the last two weeks",
            )
        )
    latest = facts.latest
    if latest is not None:
        pass_mark = rules.pass_mark if rules.pass_mark is not None else latest.fail_below
        if latest.average is not None and latest.average < pass_mark:
            out.append(
                Flag(
                    Area.RESULTS,
                    Level.HIGH,
                    f"Average of {_pts(latest.average)} in {latest.term_name}, "
                    f"below the pass mark of {_pts(pass_mark)}",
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
    out.extend(_live_flags(facts.live, rules))
    return out


def _live_flags(live: tuple[LiveSubject, ...], rules: Thresholds) -> list[Flag]:
    pass_mark = rules.pass_mark if rules.pass_mark is not None else DEFAULT_PASS
    below = sorted(
        (s for s in live if s.out_of >= MIN_LIVE_MARKS and s.percent < pass_mark),
        key=lambda s: (s.percent, s.name),
    )
    if not below:
        return []
    shown = ", ".join(f"{s.name} ({_pts(s.scored)} of {s.out_of})" for s in below[:5]) + (
        f" and {len(below) - 5} more" if len(below) > 5 else ""
    )
    return [
        Flag(
            Area.THIS_TERM,
            Level.HIGH if len(below) >= FAILING_SUBJECTS_HIGH else Level.MEDIUM,
            f"Below the pass mark so far this term in {shown}",
        )
    ]


def assess(facts: StudentFacts, rules: Thresholds | None = None) -> Assessment | None:
    flags = flags_for(facts, rules)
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
