from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest

from app.domain.cbt.attempts import GRACE, Attempt, AttemptStatus
from app.domain.cbt.exams import Exam, ExamItem, ExamKind, ExamStatus, ResultsPolicy
from app.domain.cbt.questions import (
    Content,
    Difficulty,
    Question,
    QuestionKind,
    QuestionStatus,
    check_points,
)
from app.domain.shared.errors import (
    Conflict,
    InvalidStateTransition,
    NotFound,
    ValidationFailed,
)

NOW = datetime(2026, 11, 30, 9, tzinfo=UTC)


def _single() -> Content:
    return Content.build(
        kind=QuestionKind.SINGLE_CHOICE, prompt="2+2?", options=["3", "4"], correct=[1]
    )


def test_choice_questions_check_and_mark() -> None:
    c = _single()
    assert c.answer == ("b",)
    assert c.check_response(["b"]) == ["b"]
    assert c.is_right(["b"])
    assert not c.is_right(["a"])
    assert not c.is_right([])
    with pytest.raises(ValidationFailed):
        c.check_response(["a", "b"])
    with pytest.raises(ValidationFailed):
        c.check_response("b")
    multi = Content.build(
        kind=QuestionKind.MULTIPLE_CHOICE, prompt="Evens", options=["2", "3", "4"], correct=[2, 0]
    )
    assert multi.answer == ("a", "c")
    assert multi.is_right(["c", "a"])
    assert not multi.is_right(["a"])
    assert not multi.is_right(["a", "b", "c"])


def test_choice_question_rules() -> None:
    for options, correct in (
        (["only"], [0]),
        (["a", "A "], [0]),
        (["a", "b"], []),
        (["a", "b"], [5]),
        (["a", "b"], [0, 1]),
    ):
        with pytest.raises(ValidationFailed):
            Content.build(
                kind=QuestionKind.SINGLE_CHOICE, prompt="?", options=options, correct=correct
            )
    with pytest.raises(ValidationFailed):
        Content.build(kind=QuestionKind.SINGLE_CHOICE, prompt="  ", options=["a", "b"], correct=[0])


def test_true_false_numeric_and_short_text() -> None:
    tf = Content.build(
        kind=QuestionKind.TRUE_FALSE, prompt="Sky is blue", options=None, correct=[0]
    )
    assert ([o.text for o in tf.options], tf.answer) == (["True", "False"], ("a",))
    with pytest.raises(ValidationFailed):
        Content.build(kind=QuestionKind.TRUE_FALSE, prompt="?", options=None, correct=[2])
    num = Content.build(
        kind=QuestionKind.NUMERIC,
        prompt="pi",
        options=None,
        correct=None,
        value="3.14",
        tolerance="0.01",
    )
    assert num.is_right("3.15")
    assert not num.is_right("3.2")
    assert not num.is_right("abc")
    with pytest.raises(ValidationFailed):
        num.check_response("abc")
    with pytest.raises(ValidationFailed):
        Content.build(kind=QuestionKind.NUMERIC, prompt="?", options=None, correct=None)
    with pytest.raises(ValidationFailed):
        Content.build(
            kind=QuestionKind.NUMERIC,
            prompt="?",
            options=None,
            correct=None,
            value="1",
            tolerance="-1",
        )
    with pytest.raises(ValidationFailed):
        Content.build(
            kind=QuestionKind.NUMERIC, prompt="?", options=None, correct=None, value="nan"
        )
    text = Content.build(
        kind=QuestionKind.SHORT_TEXT,
        prompt="Capital?",
        options=None,
        correct=None,
        accepted=["Abuja"],
    )
    assert text.is_right("  abuja. ")
    assert not text.is_right("Lagos")
    with pytest.raises(ValidationFailed):
        text.check_response(["x"])
    with pytest.raises(ValidationFailed):
        Content.build(kind=QuestionKind.SHORT_TEXT, prompt="?", options=None, correct=None)
    assert Content.from_json(text.to_json()) == text


def test_points_and_questions() -> None:
    assert check_points("2") == Decimal("2.00")
    for bad in ("0", "101", "x"):
        with pytest.raises(ValidationFailed):
            check_points(bad)
    q = Question.create(
        tenant_id=uuid4(),
        subject_id=uuid4(),
        grade_level="primary",
        topic="  Sums ",
        content=_single(),
        points=Decimal("1"),
        difficulty=Difficulty.EASY,
        by=uuid4(),
        now=NOW,
    )
    assert q.topic == "Sums"
    q.revise(topic=None, content=_single(), points=Decimal(2), difficulty=Difficulty.HARD, now=NOW)
    assert (q.version, q.topic) == (2, None)
    q.retire(NOW)
    assert q.status is QuestionStatus.RETIRED
    with pytest.raises(Conflict):
        q.revise(
            topic=None, content=_single(), points=Decimal(1), difficulty=Difficulty.EASY, now=NOW
        )
    with pytest.raises(ValidationFailed):
        Question.create(
            tenant_id=uuid4(),
            subject_id=uuid4(),
            grade_level="College Prep!",
            topic=None,
            content=_single(),
            points=Decimal(1),
            difficulty=Difficulty.EASY,
            by=uuid4(),
            now=NOW,
        )


def _exam(**kw: object) -> Exam:
    args: dict[str, object] = {
        "tenant_id": uuid4(),
        "title": "Week 9 test",
        "instructions": None,
        "subject_id": uuid4(),
        "grade_level": "primary",
        "class_ids": frozenset({uuid4()}),
        "term_id": None,
        "kind": ExamKind.TEST,
        "duration_minutes": 30,
        "opens_at": NOW,
        "closes_at": NOW + timedelta(hours=1),
        "max_attempts": 1,
        "shuffle_questions": True,
        "shuffle_options": True,
        "results_policy": ResultsPolicy.ON_RELEASE,
        "by": uuid4(),
        "now": NOW,
    }
    args.update(kw)
    return Exam.draft(**args)  # type: ignore[arg-type]


def _items(n: int = 3) -> list[ExamItem]:
    return [
        ExamItem(id=uuid4(), position=i, question_id=uuid4(), points=Decimal(1), content=_single())
        for i in range(1, n + 1)
    ]


def test_exam_rules() -> None:
    for bad in (
        {"title": "x"},
        {"class_ids": frozenset()},
        {"duration_minutes": 0},
        {"closes_at": NOW},
        {"closes_at": NOW + timedelta(days=61)},
        {"max_attempts": 2},
        {"kind": ExamKind.PRACTICE, "max_attempts": 11},
        {"instructions": "x" * 4001},
    ):
        with pytest.raises(ValidationFailed):
            _exam(**bad)
    practice = _exam(kind=ExamKind.PRACTICE, max_attempts=3, instructions="  Go  ")
    assert practice.instructions == "Go"
    exam = _exam()
    with pytest.raises(ValidationFailed):
        exam.check_items([*_items(1), *_items(1)][:1] * 2)
    with pytest.raises(ValidationFailed):
        exam.publish(by=uuid4(), now=NOW, items=[])
    with pytest.raises(ValidationFailed):
        exam.publish(by=uuid4(), now=NOW + timedelta(hours=2), items=_items())
    exam.publish(by=uuid4(), now=NOW, items=_items())
    assert exam.status is ExamStatus.PUBLISHED
    assert exam.is_open(NOW + timedelta(minutes=1))
    with pytest.raises(Conflict):
        exam.check_items(_items())
    with pytest.raises(Conflict):
        exam.cancel(NOW + timedelta(minutes=5))
    assert not exam.results_visible(NOW, submitted=True)
    exam.release_results(NOW)
    assert exam.results_visible(NOW, submitted=False)
    with pytest.raises(Conflict):
        exam.release_results(NOW)
    exam.close_now(NOW + timedelta(minutes=10))
    assert exam.closes_at == NOW + timedelta(minutes=10)
    with pytest.raises(Conflict):
        exam.close_now(NOW + timedelta(minutes=20))


def test_results_policies_and_cancel() -> None:
    after_submit = _exam(results_policy=ResultsPolicy.AFTER_SUBMIT)
    after_submit.publish(by=uuid4(), now=NOW, items=_items())
    assert after_submit.results_visible(NOW, submitted=True)
    assert not after_submit.results_visible(NOW, submitted=False)
    after_close = _exam(results_policy=ResultsPolicy.AFTER_CLOSE)
    assert not after_close.results_visible(NOW, submitted=True)  # still a draft
    after_close.publish(by=uuid4(), now=NOW, items=_items())
    assert not after_close.results_visible(NOW, submitted=True)
    assert after_close.results_visible(NOW + timedelta(hours=1), submitted=False)
    draft = _exam()
    draft.cancel(NOW)
    with pytest.raises(InvalidStateTransition):
        draft.cancel(NOW)
    with pytest.raises(Conflict):
        draft.close_now(NOW)
    with pytest.raises(Conflict):
        draft.release_results(NOW)


def test_attempt_clock_answers_and_marking() -> None:
    exam = _exam(closes_at=NOW + timedelta(minutes=20))
    items = _items(3)
    exam.publish(by=uuid4(), now=NOW, items=items)
    attempt = Attempt.start(
        exam=exam, items=items, student_id=uuid4(), attempt_no=1, now=NOW, seed=7
    )
    # The deadline is the exam's close, not the full 30 minutes.
    assert attempt.deadline_at == NOW + timedelta(minutes=20)
    assert sorted(attempt.item_order) == sorted(i.id for i in items)
    assert all(sorted(v) == ["a", "b"] for v in attempt.option_orders.values())
    attempt.answer(items[0], ["b"], NOW)
    attempt.answer(items[1], ["a"], NOW)
    attempt.answer(items[1], [], NOW)  # cleared
    with pytest.raises(NotFound):
        attempt.answer(_items(1)[0], ["a"], NOW)
    late = NOW + timedelta(minutes=20) + GRACE + timedelta(seconds=1)
    with pytest.raises(Conflict):
        attempt.answer(items[2], ["b"], late)
    assert attempt.time_left(late) == 0
    attempt.submit(items, late)
    assert (attempt.status, attempt.score, attempt.max_score) == (
        AttemptStatus.SUBMITTED,
        Decimal("1"),
        Decimal("3"),
    )
    assert attempt.auto_submitted
    assert attempt.percent == Decimal("33.33")
    with pytest.raises(Conflict):
        attempt.submit(items, late)
    with pytest.raises(Conflict):
        attempt.answer(items[0], ["a"], NOW)
