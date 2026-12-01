"""A class's weekly timetable for a term.

Times are minutes after midnight in the school's own time zone, so 8:00 is 480. No two periods of
a class overlap, and no teacher is in two classes at once; the database enforces both as well.

The one exception is an elective block: periods of *different electives* may run at the same time
in one class (SS2A takes Literature and Biology together, each student going to the one they chose).
Such periods are marked ``parallel``. A parallel period never overlaps a core period.

A period may carry a meeting link for a remote lesson. Only links to the well-known meeting
services are accepted, so a timetable can't be used to spread arbitrary links to students.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from itertools import combinations
from urllib.parse import urlsplit
from uuid import UUID

from app.domain.shared.errors import Conflict, ValidationFailed
from app.domain.shared.ids import new_id

_HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
MAX_PERIODS = 120
DAYS = {
    1: "Monday",
    2: "Tuesday",
    3: "Wednesday",
    4: "Thursday",
    5: "Friday",
    6: "Saturday",
    7: "Sunday",
}


#: Hosts of the meeting services a link may point to. A subdomain of one counts (us02web.zoom.us).
MEETING_HOSTS = (
    "zoom.us",
    "meet.google.com",
    "teams.microsoft.com",
    "teams.live.com",
    "meet.jit.si",
    "whereby.com",
)
MAX_LINK = 500


def meeting_link(url: str | None, field: str = "meeting_url") -> str | None:
    """A cleaned https link to a known meeting service, or None when blank."""
    value = (url or "").strip()
    if not value:
        return None
    bad = ValidationFailed(
        "Use an https link from Zoom, Google Meet, Microsoft Teams, Jitsi or Whereby.",
        details={"field": field},
        code="meeting_link_not_allowed",
    )
    if len(value) > MAX_LINK or any(c.isspace() for c in value):
        raise bad
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        raise bad from None
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or parts.username or parts.password or port not in (None, 443):
        raise bad
    if not any(host == h or host.endswith("." + h) for h in MEETING_HOSTS):
        raise bad
    return value


def minutes(hhmm: str) -> int:
    match = _HHMM.match(hhmm)
    if not match:
        raise ValidationFailed("Use the 24-hour time, like 08:30.", details={"field": "time"})
    return int(match.group(1)) * 60 + int(match.group(2))


def hhmm(value: int) -> str:
    return f"{value // 60:02d}:{value % 60:02d}"


@dataclass(frozen=True, slots=True)
class Period:
    id: UUID
    day: int
    start: int
    end: int
    subject_id: UUID | None
    teacher_id: UUID | None
    label: str | None
    room: str | None
    parallel: bool = False
    meeting_url: str | None = None

    @classmethod
    def new(
        cls,
        *,
        day: int,
        start: str,
        end: str,
        subject_id: UUID | None,
        teacher_id: UUID | None,
        label: str | None,
        room: str | None,
        parallel: bool = False,
        meeting_url: str | None = None,
    ) -> Period:
        if day not in DAYS:
            raise ValidationFailed("Pick a day from 1 (Monday) to 7.", details={"field": "day"})
        begins, ends = minutes(start), minutes(end)
        if ends <= begins:
            raise ValidationFailed("A period must end after it starts.", details={"field": "end"})
        if ends - begins > 240:
            raise ValidationFailed(
                "A period can't be longer than 4 hours.", details={"field": "end"}
            )
        clean_label = " ".join((label or "").split())[:60] or None
        if subject_id is None and clean_label is None:
            raise ValidationFailed(
                "Give a subject, or a label such as Break or Assembly.", details={"field": "label"}
            )
        if subject_id is None and teacher_id is not None:
            raise ValidationFailed(
                "Only a subject period has a teacher.", details={"field": "teacher_id"}
            )
        if parallel and subject_id is None:
            raise ValidationFailed(
                "Only an elective period can run beside others.", details={"field": "subject_id"}
            )
        return cls(
            id=new_id(),
            day=day,
            start=begins,
            end=ends,
            subject_id=subject_id,
            teacher_id=teacher_id,
            label=clean_label,
            room=" ".join((room or "").split())[:40] or None,
            parallel=parallel,
            meeting_url=meeting_link(meeting_url),
        )

    def overlaps(self, other: Period) -> bool:
        return self.day == other.day and self.start < other.end and other.start < self.end


def check_week(periods: list[Period]) -> None:
    """No two periods of the same class overlap, except different electives in one block."""
    if len(periods) > MAX_PERIODS:
        raise ValidationFailed(
            f"Use at most {MAX_PERIODS} periods a week.", details={"field": "periods"}
        )
    ordered = sorted(periods, key=lambda p: (p.day, p.start))
    for a, b in combinations(ordered, 2):
        if not a.overlaps(b):
            continue
        if a.parallel and b.parallel and a.subject_id != b.subject_id:
            continue
        later = max(a.start, b.start)
        raise Conflict(
            f"Two periods overlap on {DAYS[a.day]} at {hhmm(later)}.",
            code="periods_overlap",
            details={"day": a.day, "start": hhmm(later)},
        )
