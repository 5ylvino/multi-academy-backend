from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from app.domain.external_exams.exams import (
    EntryStatus,
    ExamEntry,
    ExternalExam,
    Grading,
    SubjectResult,
    candidate_number,
    check_result,
    is_credit,
    meets_target,
    total_score,
)
from app.domain.shared.errors import Conflict, ValidationFailed

NOW = datetime(2026, 11, 30, tzinfo=UTC)


def _exam(**changes: object) -> ExternalExam:
    values: dict[str, object] = {
        "tenant_id": uuid4(),
        "body_id": uuid4(),
        "name": " WASSCE  2027 ",
        "year": 2027,
        "grading": Grading.NINE_POINT,
        "grade_levels": ["ss3", "ss3"],
        "min_subjects": 7,
        "max_subjects": 9,
        "required_codes": ["eng", "mth"],
        "credits_needed": 5,
        "register_by": None,
        "now": NOW,
    }
    values.update(changes)
    return ExternalExam.create(**values)  # type: ignore[arg-type]


def test_exam_is_tidied() -> None:
    exam = _exam()
    assert (exam.name, exam.grade_levels, exam.required_codes) == (
        "WASSCE 2027",
        ("ss3",),
        ("ENG", "MTH"),
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"year": 1999},
        {"grade_levels": []},
        {"min_subjects": 10},
        {"max_subjects": 13},
        {"credits_needed": 10},
        {"credits_needed": 1},  # fewer than the required subjects
        {"required_codes": ["bad code!"]},
    ],
)
def test_bad_exams(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationFailed):
        _exam(**changes)


def test_entry_lifecycle() -> None:
    exam = _exam(min_subjects=2, max_subjects=3, credits_needed=2)
    a, b, c, d = uuid4(), uuid4(), uuid4(), uuid4()
    entry = ExamEntry.create(
        exam=exam, student_id=uuid4(), subject_ids=[a, b, a], candidate_number=None, now=NOW
    )
    assert entry.subject_ids == (a, b)
    with pytest.raises(ValidationFailed) as err:
        entry.change_subjects(exam, [a, b, c, d])
    assert err.value.code == "subject_count"
    entry.set_candidate_number(" 4250101001 ")
    assert entry.candidate_number == "4250101001"
    exam.close()
    with pytest.raises(Conflict):
        entry.change_subjects(exam, [a, c])
    entry.set_candidate_number("4250101002")  # numbers arrive late
    exam.reopen()
    entry.withdraw(exam)
    assert entry.status is EntryStatus.WITHDRAWN
    with pytest.raises(Conflict):
        entry.set_candidate_number("4250101003")


def test_candidate_numbers() -> None:
    assert candidate_number("  ") is None
    for bad in ("12", "A" * 25, "12 34"):
        with pytest.raises(ValidationFailed):
            candidate_number(bad)


@pytest.mark.parametrize(
    ("grading", "raw", "clean"),
    [
        (Grading.NINE_POINT, " b3 ", "B3"),
        (Grading.BECE, "c", "C"),
        (Grading.SCORE_100, "071", "71"),
        (Grading.SCORE_100, "100", "100"),
    ],
)
def test_results_are_checked(grading: Grading, raw: str, clean: str) -> None:
    assert check_result(grading, raw) == clean


@pytest.mark.parametrize(
    ("grading", "raw"),
    [
        (Grading.NINE_POINT, "A2"),
        (Grading.BECE, "B"),
        (Grading.SCORE_100, "101"),
        (Grading.SCORE_100, "70.5"),
        (Grading.SCORE_100, "abc"),
    ],
)
def test_bad_results(grading: Grading, raw: str) -> None:
    with pytest.raises(ValidationFailed):
        check_result(grading, raw)


def test_credits_and_target() -> None:
    assert is_credit(Grading.NINE_POINT, "C6")
    assert not is_credit(Grading.NINE_POINT, "D7")
    assert is_credit(Grading.BECE, "A")
    assert not is_credit(Grading.BECE, "P")
    assert is_credit(Grading.SCORE_100, "50")
    exam = _exam(min_subjects=2, credits_needed=3)
    ids = {code: uuid4() for code in ("ENG", "MTH", "BIO", "CHM")}
    codes = {v: k for k, v in ids.items()}

    def res(**grades: str) -> list[SubjectResult]:
        return [SubjectResult(ids[k], v) for k, v in grades.items()]

    assert meets_target(exam, res(ENG="C6", MTH="B3", BIO="A1"), codes)
    assert not meets_target(exam, res(ENG="D7", MTH="B3", BIO="A1", CHM="A1"), codes)
    assert not meets_target(exam, res(ENG="C4", MTH="B3"), codes)
    assert total_score(res(ENG="64", MTH="71")) == 135
