"""How the old system's values map onto this one. Each function returns None (or raises
``Unmappable`` with a plain reason) instead of guessing, so the import report can list what a
person must fix by hand.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime

from app.domain.academics.structure import SchoolLevelCode, TermCode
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

_LEVELS = {
    "nursery": SchoolLevelCode.NURSERY,
    "creche": SchoolLevelCode.NURSERY,
    "kg": SchoolLevelCode.NURSERY,
    "primary": SchoolLevelCode.PRIMARY,
    "secondary": SchoolLevelCode.SECONDARY,
    "jss": SchoolLevelCode.SECONDARY,
    "sss": SchoolLevelCode.SECONDARY,
    "ss": SchoolLevelCode.SECONDARY,
}

_TERM_CODES = {
    "first": TermCode.FIRST,
    "1": TermCode.FIRST,
    "1st": TermCode.FIRST,
    "second": TermCode.SECOND,
    "2": TermCode.SECOND,
    "2nd": TermCode.SECOND,
    "third": TermCode.THIRD,
    "3": TermCode.THIRD,
    "3rd": TermCode.THIRD,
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


def level(raw: str | None) -> SchoolLevelCode:
    key = (raw or "").strip().lower()
    found = _LEVELS.get(key)
    if found is None:
        raise Unmappable(f"unknown school level {raw!r}")
    return found


def term_code(code: str | None, name: str | None) -> TermCode:
    for raw in (code, name):
        key = (raw or "").strip().lower().replace("_term", "").replace(" term", "")
        key = key.removeprefix("term_").removeprefix("term ")
        if key in _TERM_CODES:
            return _TERM_CODES[key]
        words = re.findall(r"[a-z0-9]+", key)
        for word in words:
            if word in _TERM_CODES:
                return _TERM_CODES[word]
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
