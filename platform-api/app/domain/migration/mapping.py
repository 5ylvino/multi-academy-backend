"""How the old system's values map onto this one. Each function returns None (or raises
``Unmappable`` with a plain reason) instead of guessing, so the import report can list what a
person must fix by hand.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime

from app.domain.academics.grade_levels import GradeLevel, Stage
from app.domain.attendance.register import AttendanceStatus
from app.domain.identity.roles import SchoolRole


class Unmappable(Exception):
    """A record that can't be brought over as it is; the message says why."""


#: Old role names that differ from today's.
ROLE_ALIASES = {
    "teacher": SchoolRole.SUBJECT_TEACHER.value,
    "admin": SchoolRole.SCHOOL_ADMIN.value,
    "accountant": SchoolRole.BURSAR.value,
    "staff": SchoolRole.ADMINISTRATIVE_STAFF.value,
    "security": SchoolRole.GUARD.value,
    "proprietor": SchoolRole.DIRECTOR.value,
    "owner": SchoolRole.DIRECTOR.value,
}
_KNOWN_ROLES = {r.value for r in SchoolRole}

#: The old system's bands and the stages of today's levels they cover.
_BANDS: dict[str, frozenset[Stage]] = {
    "nursery": frozenset({Stage.EARLY_CHILDHOOD}),
    "creche": frozenset({Stage.EARLY_CHILDHOOD}),
    "kg": frozenset({Stage.EARLY_CHILDHOOD}),
    "primary": frozenset({Stage.PRIMARY}),
    "secondary": frozenset({Stage.LOWER_SECONDARY, Stage.UPPER_SECONDARY}),
    "jss": frozenset({Stage.LOWER_SECONDARY}),
    "sss": frozenset({Stage.UPPER_SECONDARY}),
    "ss": frozenset({Stage.UPPER_SECONDARY}),
}

#: Common ways class names spell a level, rewritten to the preset's spelling.
_NAME_ALIASES = (
    (re.compile(r"^(?:jss|js|junior secondary|junior)\s*"), "jss"),
    (re.compile(r"^(?:sss|ss|senior secondary|senior)\s*"), "ss"),
    (re.compile(r"^(?:primary|pry|pri|basic)\s*"), "primary"),
    (re.compile(r"^(?:nursery|nur)\s*"), "nursery"),
)

_TERM_NUMBERS = {
    "first": 1,
    "1": 1,
    "1st": 1,
    "second": 2,
    "2": 2,
    "2nd": 2,
    "third": 3,
    "3": 3,
    "3rd": 3,
}

_ATTENDANCE = {
    "present": AttendanceStatus.PRESENT,
    "late": AttendanceStatus.LATE,
    "absent": AttendanceStatus.ABSENT,
    "excused": AttendanceStatus.EXCUSED,
    "sick": AttendanceStatus.EXCUSED,
    "leave": AttendanceStatus.EXCUSED,
}


def json_list(raw: str | None) -> list[str]:
    """The old system stored lists as JSON text (sometimes comma-separated)."""
    if raw is None or not raw.strip():
        return []
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        return [p.strip() for p in raw.split(",") if p.strip()]
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    return []


def roles(raw: str | None) -> tuple[frozenset[str], list[str]]:
    """Today's roles, and the old ones that have no equivalent (to report)."""
    out: set[str] = set()
    dropped: list[str] = []
    for name in json_list(raw):
        key = name.strip().lower().replace("-", "_").replace(" ", "_")
        mapped = ROLE_ALIASES.get(key, key)
        if mapped in _KNOWN_ROLES:
            out.add(mapped)
        else:
            dropped.append(name)
    return frozenset(out), dropped


def band_stages(raw: str | None) -> frozenset[Stage]:
    """The stages an old band ("primary", "secondary", ...) covers."""
    key = (raw or "").strip().lower()
    found = _BANDS.get(key)
    if found is None:
        raise Unmappable(f"unknown school level {raw!r}")
    return found


def _squash(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def level_for_class(name: str, band: str | None, levels: list[GradeLevel]) -> str:
    """Which of the school's levels an old class is in, read from its name ("JSS 1 Gold" is
    in JSS 1, "Pry 4B" in Primary 4) and checked against its old band. A band with a single
    level settles it without the name."""
    stages = band_stages(band)
    fitting = [g for g in levels if g.stage in stages]
    spelled = name.strip().lower()
    for pattern, replacement in _NAME_ALIASES:
        spelled = pattern.sub(replacement, spelled, count=1)
    squashed = _squash(spelled)
    best: GradeLevel | None = None
    best_len = 0
    for g in fitting:
        for key in {_squash(g.name), _squash(g.code)}:
            if not key or not squashed.startswith(key):
                continue
            rest = squashed[len(key) :]
            if rest[:1].isdigit():  # "primary1" must not match "primary10"
                continue
            if len(key) > best_len:
                best, best_len = g, len(key)
    if best is not None:
        return best.code
    if len(fitting) == 1:
        return fitting[0].code
    raise Unmappable(f"can't tell which level class {name!r} is in; create it here by hand")


def term_number(code: str | None, name: str | None) -> int:
    """The term's place in its session (1 for the first term)."""
    for raw in (code, name):
        key = (raw or "").strip().lower().replace("_term", "").replace(" term", "")
        key = key.removeprefix("term_").removeprefix("term ")
        if key in _TERM_NUMBERS:
            return _TERM_NUMBERS[key]
        words = re.findall(r"[a-z0-9]+", key)
        for word in words:
            if word in _TERM_NUMBERS:
                return _TERM_NUMBERS[word]
    raise Unmappable(f"can't tell which term {code or name!r} is")


_DATE_FORMATS = ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d")


def day(raw: str | date | datetime | None) -> date | None:
    """Dates were stored as text in several shapes; day-first for slashes (Nigerian usage)."""
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    text = raw.strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except ValueError:
        pass
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise Unmappable(f"unreadable date {raw!r}")


def attendance(raw: str | None) -> AttendanceStatus:
    found = _ATTENDANCE.get((raw or "").strip().lower())
    if found is None:
        raise Unmappable(f"unknown attendance status {raw!r}")
    return found


def code_from(name: str, fallback: str) -> str:
    """A class or subject code when the old one is missing or unusable."""
    text = re.sub(r"[^A-Za-z0-9]", "", name).upper()
    return (text or fallback)[:16]


def usable_password_hash(raw: str | None) -> bool:
    """Only the old scrypt format can be verified here."""
    return bool(raw) and str(raw).startswith("scrypt$") and str(raw).count("$") == 5
