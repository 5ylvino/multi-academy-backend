"""How old-system values map onto this system's (the import from the old school databases)."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import pytest

from app.domain.academics.structure import SchoolLevelCode, TermCode
from app.domain.attendance.register import AttendanceStatus
from app.domain.documents.document import DocumentKind
from app.domain.migration import mapping, report_cards
from app.domain.migration.mapping import Unmappable
from app.use_cases.documents.layouts import build
from app.use_cases.shared.printable import Note, PrintHeader, Table

PDF_BASE = {"generated_at": "2026-11-30T10:00:00+00:00", "timezone": "Africa/Lagos"}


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


# ---- report cards from the old system ------------------------------------------------------


MATHS, SCIENCE = uuid4(), uuid4()


def _stand_in(name: str) -> UUID:
    return uuid5(NAMESPACE_URL, name)


def test_subject_scores_parse_the_old_records() -> None:
    raw = json.dumps(
        [
            {
                "subjectId": "m",
                "caScore": 30,
                "examScore": "50",
                "totalScore": 80,
                "grade_title": "A",
            },
            {"subject": "Basic Science", "caScore": 20, "examScore": 40, "grade": "C"},
            {"subject": "Never scored"},
            {"subjectId": "m", "totalScore": 10},  # the same subject twice: first wins
            "junk",
            {"caScore": 1},  # no subject at all
        ]
    )
    scores = report_cards.subject_scores(raw, {"m": (MATHS, "Mathematics")}, _stand_in)
    assert [(s.subject_name, s.total, s.grade) for s in scores] == [
        ("Mathematics", Decimal("80.00"), "A"),
        ("Basic Science", Decimal("60.00"), "C"),
    ]
    assert scores[1].subject_id == _stand_in("Basic Science")
    assert report_cards.subject_scores(None, {}, _stand_in) == []


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        ("not json", "not readable"),
        ('{"a": 1}', "not a list"),
        ('[{"subject": "X", "totalScore": "lots"}]', "not a number"),
        ('[{"subject": "X", "totalScore": -1}]', "out of range"),
        ('[{"subject": "X", "totalScore": "NaN"}]', "out of range"),
    ],
)
def test_subject_scores_refuse_bad_records(raw: str, reason: str) -> None:
    with pytest.raises(Unmappable, match=reason):
        report_cards.subject_scores(raw, {}, _stand_in)


def _ctx() -> report_cards.CardContext:
    return report_cards.CardContext(
        class_id=uuid4(),
        class_name="Primary 3",
        school_level="primary",
        class_teacher="Tunde Bello",
        term_id=uuid4(),
        term_name="First Term",
        term_code="first",
        session_name="2025/2026",
        starts_on=date(2025, 9, 8),
        ends_on=date(2025, 12, 12),
        next_term_starts_on=date(2026, 1, 5),
    )


def _score(subject: UUID, total: str, ca: str | None = None) -> report_cards.OldSubjectScore:
    return report_cards.OldSubjectScore(
        subject_id=subject,
        subject_name="Mathematics" if subject == MATHS else "Basic Science",
        ca=None if ca is None else Decimal(ca),
        exam=None,
        total=Decimal(total),
        grade="A",
        remark="Excellent",
    )


def test_cards_rank_the_class_like_a_release_here() -> None:
    ada, bola, chidi = uuid4(), uuid4(), uuid4()
    attendance = {"present": 58, "late": 0, "absent": 2, "excused": 0, "days": 60}
    cards = report_cards.build_cards(
        _ctx(),
        [
            report_cards.CardInput(
                ada, "Ada", [_score(MATHS, "80", "30"), _score(SCIENCE, "60")], attendance
            ),
            report_cards.CardInput(bola, "Bola", [_score(MATHS, "70")], attendance),
            report_cards.CardInput(chidi, "Chidi", [], attendance),
        ],
    )
    a, b, c = cards[ada], cards[bola], cards[chidi]
    assert (a["average"], a["position"], a["out_of"]) == ("70.00", 1, 2)
    assert (b["average"], b["position"]) == ("70.00", 1)  # ties share the place
    assert (c["average"], c["position"], c["subjects"]) == (None, None, [])
    assert a["class_average"] == "70.00"
    science, maths = a["subjects"]  # alphabetical
    assert maths["parts"] == {"ca": "30"}
    assert (maths["position"], maths["out_of"], maths["highest"], maths["lowest"]) == (
        1,
        2,
        "80",
        "70",
    )
    assert maths["class_average"] == "75.00"
    assert science["out_of"] == 1
    assert a["imported"] is True
    assert a["scale"] == []
    assert a["grade"] is None
    assert a["next_term_starts_on"] == "2026-01-05"

    page = build(
        DocumentKind.REPORT_CARD,
        {**PDF_BASE, "card": {**a, "released": True}},
        PrintHeader(school_name="S"),
        reference="R",
    )
    table = page.blocks[1]
    assert isinstance(table, Table)
    assert "Continuous assessment" in [col.label for col in table.columns]
    assert any(isinstance(n, Note) and n.heading == "Record" for n in page.blocks)
