"""How old-system values map onto this system's (the import from the old school databases)."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from app.domain.academics.structure import SchoolLevelCode, TermCode
from app.domain.attendance.register import AttendanceStatus
from app.domain.migration import mapping
from app.domain.migration.mapping import Unmappable


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, []),
        ("  ", []),
        ('["a", " b ", ""]', ["a", "b"]),
        ('"single"', ["single"]),
        ("a, b,,c", ["a", "b", "c"]),
        ("{}", []),
    ],
)
def test_json_list(raw: str | None, expected: list[str]) -> None:
    assert mapping.json_list(raw) == expected


def test_roles_map_old_names_and_report_the_rest() -> None:
    roles, dropped = mapping.roles('["Teacher", "admin", "accountant", "class-teacher", "cook"]')
    assert roles == frozenset({"subject_teacher", "school_admin", "bursar", "class_teacher"})
    assert dropped == ["cook"]
    assert mapping.roles('["owner"]')[0] == frozenset({"director"})
    assert mapping.roles(None) == (frozenset(), [])


def test_levels() -> None:
    assert mapping.level(" JSS ") is SchoolLevelCode.SECONDARY
    assert mapping.level("creche") is SchoolLevelCode.NURSERY
    with pytest.raises(Unmappable, match="unknown school level"):
        mapping.level("university")
    with pytest.raises(Unmappable):
        mapping.level(None)


@pytest.mark.parametrize(
    ("code", "name", "expected"),
    [
        ("first", None, TermCode.FIRST),
        ("FIRST_TERM", None, TermCode.FIRST),
        (None, "2nd Term", TermCode.SECOND),
        ("t3", "Third term 2025", TermCode.THIRD),
        ("term_1", None, TermCode.FIRST),
    ],
)
def test_term_codes(code: str | None, name: str | None, expected: TermCode) -> None:
    assert mapping.term_code(code, name) is expected


def test_term_code_refuses_to_guess() -> None:
    with pytest.raises(Unmappable, match="which term"):
        mapping.term_code("summer", "Summer school")


def test_days_in_the_old_shapes() -> None:
    assert mapping.day(None) is None
    assert mapping.day(" ") is None
    assert mapping.day("2025-09-08") == date(2025, 9, 8)
    assert mapping.day("2025-09-08T10:00:00Z") == date(2025, 9, 8)
    assert mapping.day("08/09/2025") == date(2025, 9, 8)  # day first
    assert mapping.day("08-09-2025") == date(2025, 9, 8)
    assert mapping.day("2025/09/08") == date(2025, 9, 8)
    assert mapping.day(date(2025, 1, 2)) == date(2025, 1, 2)
    assert mapping.day(datetime(2025, 1, 2, 23, tzinfo=UTC)) == date(2025, 1, 2)
    with pytest.raises(Unmappable, match="unreadable date"):
        mapping.day("next monday")


def test_attendance_statuses() -> None:
    assert mapping.attendance("Present") is AttendanceStatus.PRESENT
    assert mapping.attendance("sick") is AttendanceStatus.EXCUSED
    assert mapping.attendance("leave") is AttendanceStatus.EXCUSED
    with pytest.raises(Unmappable, match="unknown attendance status"):
        mapping.attendance("holiday")


def test_codes_and_password_hashes() -> None:
    assert mapping.code_from("Primary 3 (A)", "X") == "PRIMARY3A"
    assert mapping.code_from("!!!", "SUBJ1") == "SUBJ1"
    assert len(mapping.code_from("A very long class name indeed", "X")) == 16
    assert mapping.usable_password_hash("scrypt$14$8$1$salt$key")
    assert not mapping.usable_password_hash("$2b$12$bcrypt")
    assert not mapping.usable_password_hash("scrypt$broken")
    assert not mapping.usable_password_hash(None)
