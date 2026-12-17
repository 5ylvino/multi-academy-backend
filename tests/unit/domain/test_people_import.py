"""Reading a school's own spreadsheet: matching columns, and reading cells typed every way."""

from __future__ import annotations

from datetime import date

import pytest

from app.domain.identity.guardians import Relationship
from app.domain.identity.people_import import (
    ImportKind,
    column_letter,
    compose_name,
    match_key,
    name_key,
    normalise_header,
    read_admission_no,
    read_date,
    read_email,
    read_gender,
    read_phone,
    read_relationship,
    read_roles,
    split_list,
    suggest_mapping,
    tidy_name,
    unique_headers,
)
from app.domain.identity.profile import Gender
from app.domain.identity.roles import SchoolRole
from app.domain.shared.errors import ValidationFailed

TODAY = date(2026, 12, 17)


def _map(
    kind: ImportKind, headers: list[str], samples: list[list[str]] | None = None
) -> dict[str, str | None]:
    return dict(
        zip(headers, suggest_mapping(kind, headers, samples or [[] for _ in headers]), strict=True)
    )


def test_nigerian_student_list_headers() -> None:
    headers = ["S/N", "SURNAME", "OTHER NAMES", "Sex", "D.O.B", "Adm. No", "Class",
               "Father's Name", "Father's Phone No", "Father's Occupation", "Mother's E-mail",
               "Parent/Guardian Name", "Relationship", "State of Origin"]  # fmt: skip
    assert _map(ImportKind.STUDENTS, headers) == {
        "S/N": None,
        "SURNAME": "last_name",
        "OTHER NAMES": "first_name",
        "Sex": "gender",
        "D.O.B": "date_of_birth",
        "Adm. No": "admission_no",
        "Class": "class",
        "Father's Name": "father_name",
        "Father's Phone No": "father_phone",
        "Father's Occupation": None,
        "Mother's E-mail": "mother_email",
        "Parent/Guardian Name": "guardian_name",
        "Relationship": "guardian_relationship",
        "State of Origin": None,
    }


def test_each_field_is_used_once_and_values_fill_gaps() -> None:
    headers = ["Name", "Full Name", "Column C", "Column D"]
    samples = [
        ["A B", "C D"],
        ["A B", "C D"],
        ["a@b.ng", "c@d.ng"],
        ["0803 123 4567", "08051234567"],
    ]
    assert _map(ImportKind.STAFF, headers, samples) == {
        "Name": "full_name",
        "Full Name": None,
        "Column C": "email",
        "Column D": "phone",
    }
    assert _map(ImportKind.PARENTS, ["Parent Name", "Email Address", "Wards", "Relation"]) == {
        "Parent Name": "full_name",
        "Email Address": "email",
        "Wards": "children",
        "Relation": "relationship",
    }
    assert _map(ImportKind.STAFF, ["Staff Name", "Designation", "Department"]) == {
        "Staff Name": "full_name",
        "Designation": "role",
        "Department": "section",
    }


def test_names() -> None:
    assert compose_name("", "ADA", "chioma", "OBI") == "Ada Chioma Obi"
    assert compose_name("OBI, Ada", "x", "", "y") == "Ada Obi"
    assert compose_name("  ngozi   eze ", "", "", "") == "Ngozi Eze"
    assert tidy_name("O'NEIL mcdonald DeLuca van DIJK") == "O'Neil McDonald DeLuca van Dijk"
    assert name_key("Obi Ada") == name_key("ADA  obi")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("21/03/2014", date(2014, 3, 21)),
        ("03/04/2014", date(2014, 4, 3)),  # day first
        ("04/23/2014", date(2014, 4, 23)),  # only month first can be right
        ("2014-03-21", date(2014, 3, 21)),
        ("2014/3/21", date(2014, 3, 21)),
        ("21.3.14", date(2014, 3, 21)),
        ("4-Mar-2013", date(2013, 3, 4)),
        ("4th March 2013", date(2013, 3, 4)),
        ("March 4, 2013", date(2013, 3, 4)),
        ("41000", date(2012, 4, 1)),  # an Excel date serial
        ("2014-03-21 00:00", date(2014, 3, 21)),
        ("1/1/85", date(1985, 1, 1)),
        ("", None),
    ],
)
def test_dates(text: str, expected: date | None) -> None:
    assert read_date(text, today=TODAY) == expected


@pytest.mark.parametrize("text", ["31/02/2014", "yesterday", "13/13/2013"])
def test_unreadable_dates(text: str) -> None:
    with pytest.raises(ValidationFailed) as exc:
        read_date(text, today=TODAY)
    assert exc.value.code == "date_unreadable"


def test_cells() -> None:
    assert read_gender("F") is Gender.FEMALE
    assert read_gender("boy") is Gender.MALE
    assert read_gender("") is None
    with pytest.raises(ValidationFailed):
        read_gender("x")
    assert read_phone("8031234567") == "+2348031234567"  # Excel dropped the 0
    assert read_phone("0803-123-4567") == "+2348031234567"
    with pytest.raises(ValidationFailed):
        read_phone("12")
    assert read_email(" <Ada@Example.COM> ") is not None
    assert read_email("") is None
    with pytest.raises(ValidationFailed):
        read_email("not-an-email")
    assert read_admission_no(" 2026/0042 ") == "2026/0042"
    with pytest.raises(ValidationFailed):
        read_admission_no("has spaces in it")
    assert read_relationship("Mummy") is Relationship.MOTHER
    assert read_relationship("Uncle") is Relationship.OTHER
    assert read_relationship("") is Relationship.GUARDIAN
    with pytest.raises(ValidationFailed):
        read_relationship("landlord")


def test_roles() -> None:
    assert read_roles("") == {SchoolRole.SUBJECT_TEACHER}
    assert read_roles("Teacher, Form Master") == {
        SchoolRole.SUBJECT_TEACHER,
        SchoolRole.CLASS_TEACHER,
    }
    assert read_roles("Vice Principal & Bursar") == {SchoolRole.VICE_PRINCIPAL, SchoolRole.BURSAR}
    assert read_roles("school_admin") == {SchoolRole.SCHOOL_ADMIN}
    for bad in ("student", "parent", "astronaut"):
        with pytest.raises(ValidationFailed):
            read_roles(bad)


def test_lists_and_keys() -> None:
    assert split_list("2026/0042, 2026/0043;2026/0042\nAda Obi") == [
        "2026/0042",
        "2026/0043",
        "Ada Obi",
    ]
    assert match_key("JSS-1 A") == match_key("jss1a")
    assert normalise_header("Father's E-mail") == "father s e mail"
    assert unique_headers(["Name", "", "name"]) == ["Name", "Column B", "name (2)"]
    assert column_letter(0) == "A"
    assert column_letter(27) == "AB"
