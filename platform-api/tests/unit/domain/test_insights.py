from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

from app.domain.assessment.repositories import CardFigures
from app.domain.insights.risk import (
    Area,
    CardSummary,
    Days,
    Level,
    StudentFacts,
    assess,
    fail_cutoff,
    rank,
)
from app.use_cases.insights.at_risk import summarise
from app.use_cases.insights.comments import Which, _student, system_prompt

D = Decimal


def _card(average: str | None, failing: tuple[tuple[str, Decimal], ...] = ()) -> CardSummary:
    return CardSummary(
        term_name="First term",
        average=D(average) if average else None,
        fail_below=D(40),
        failing=failing,
    )


def test_days_rate_leaves_out_excused() -> None:
    assert Days(present=8, late=1, absent=1, excused=5).rate == D("0.9")
    assert Days(excused=3).rate is None


def test_no_flags_means_not_listed() -> None:
    facts = StudentFacts(student_id=uuid4(), term=Days(present=30), recent=Days(present=10))
    assert assess(facts) is None
    # Too few marked days to judge attendance.
    few = StudentFacts(student_id=uuid4(), term=Days(present=1, absent=5), recent=Days())
    assert assess(few) is None


def test_attendance_levels() -> None:
    medium = assess(
        StudentFacts(student_id=uuid4(), term=Days(present=17, absent=3), recent=Days())
    )
    assert medium is not None
    assert medium.level is Level.MEDIUM
    assert medium.flags[0].reason == "Attended 85% of school days this term (3 absent of 20)"
    high = assess(
        StudentFacts(student_id=uuid4(), term=Days(present=7, absent=3), recent=Days(absent=3))
    )
    assert high is not None
    assert high.level is Level.HIGH
    assert [f.area for f in high.flags] == [Area.ATTENDANCE, Area.ATTENDANCE]
    assert high.flags[1].reason == "Absent 3 days in the last two weeks"


def test_results_flags() -> None:
    six = tuple((f"Subject {i}", D(30 + i)) for i in range(6))
    latest = _card("35.5", six)
    previous = CardSummary(term_name="Third term", average=D("50"), fail_below=D(40))
    a = assess(
        StudentFacts(
            student_id=uuid4(), term=Days(), recent=Days(), latest=latest, previous=previous
        )
    )
    assert a is not None
    reasons = [f.reason for f in a.flags]
    assert reasons == [
        "Average of 35.5 in First term, below the pass mark of 40.0",
        "Failed 6 subjects in First term: Subject 0, Subject 1, Subject 2, Subject 3, "
        "Subject 4 and 1 more",
        "Average fell 14.5 points, from 50.0 in Third term to 35.5 in First term",
    ]
    one = assess(
        StudentFacts(
            student_id=uuid4(),
            term=Days(),
            recent=Days(),
            latest=_card("60", (("Maths", D(39)),)),
        )
    )
    assert one is not None
    assert one.level is Level.MEDIUM
    assert one.flags[0].reason == "Failed 1 subject in First term: Maths"


def test_three_mediums_make_high_and_rank_order() -> None:
    three = assess(
        StudentFacts(
            student_id=uuid4(),
            term=Days(present=17, absent=3),
            recent=Days(absent=3),
            latest=_card("60", (("Maths", D(39)),)),
        )
    )
    assert three is not None
    assert three.level is Level.HIGH
    medium = assess(
        StudentFacts(student_id=uuid4(), term=Days(present=17, absent=3), recent=Days())
    )
    assert medium is not None
    assert rank([medium, three]) == [three, medium]


def test_fail_cutoff_from_scale() -> None:
    scale = [(D(70), D(100)), (D(0), D(39)), (D(40), D(49)), (D(50), D(69))]
    assert fail_cutoff(scale) == D(40)
    assert fail_cutoff([(D(0), D(100))]) is None


def test_summarise_card_figures() -> None:
    card = CardFigures(
        term_id=uuid4(),
        student_id=uuid4(),
        average="45.50",
        subjects=[("Maths", "28.00"), ("English", "63.00"), ("Art", "bad")],
        bands=[("0", "39"), ("40", "59"), ("60", "100"), ("x", "y")],
    )
    s = summarise(card, "Second term")
    assert s is not None
    assert (s.average, s.fail_below, s.failing) == (D("45.50"), D(40), (("Maths", D("28.00")),))
    flat = CardFigures(
        term_id=uuid4(), student_id=uuid4(), average=None, subjects=[], bands=[("0", "100")]
    )
    assert summarise(flat, "T") is None


def test_comment_prompt_sends_first_name_and_figures_only() -> None:
    card = {
        "student": {"id": str(uuid4()), "name": "Ada Obi"},
        "average": "74.50",
        "grade": "B",
        "position": 12,
        "out_of": 30,
        "class_average": "60.00",
        "attendance": {"present": 50, "absent": 2},
        "subjects": [
            {
                "subject_name": "Mathematics",
                "total": "84.00",
                "cumulative": None,
                "earlier_totals": [],
                "grade": "A",
                "remark": "Excellent",
                "class_average": "70.00",
            }
        ],
    }
    out = _student(card)
    assert out["first_name"] == "Ada"
    assert out["position"] is None  # below the top ten
    assert out["subjects"][0]["score"] == "84.00"
    assert "Obi" not in str(out)
    assert "class teacher" in system_prompt(Which.TEACHER, level="primary", term="First term")
    assert "200 characters" in system_prompt(Which.HEAD, level="primary", term="First term")


def test_school_thresholds() -> None:
    from app.domain.insights.risk import Thresholds

    rules = Thresholds.for_school(
        low_attendance_percent=95, absence_run=0, pass_mark=D(50), registers_per_day=2
    )
    facts = StudentFacts(
        student_id=uuid4(),
        term=Days(present=18, absent=2),
        recent=Days(absent=5),
        latest=_card("45"),
    )
    a = assess(facts, rules)
    assert a is not None
    assert [f.reason for f in a.flags] == [
        "Attended 90% of register sessions this term (2 absent of 20)",
        "Average of 45.0 in First term, below the pass mark of 50.0",
    ]
    assert a.flags[0].level is Level.MEDIUM  # 80% would be high
    # With the defaults neither applies.
    assert assess(facts) is not None
    assert [f.area for f in assess(facts).flags] == [Area.ATTENDANCE]  # type: ignore[union-attr]


def test_live_marks() -> None:
    from app.domain.insights.risk import LiveSubject

    live = (
        LiveSubject("Mathematics", D("10"), 40),
        LiveSubject("English", D("5"), 20),  # too few marks yet
        LiveSubject("Basic Science", D("30"), 40),
    )
    a = assess(StudentFacts(student_id=uuid4(), term=Days(), recent=Days(), live=live))
    assert a is not None
    assert a.level is Level.MEDIUM
    assert a.flags[0].area is Area.THIS_TERM
    assert a.flags[0].reason == "Below the pass mark so far this term in Mathematics (10.0 of 40)"
    three = tuple(LiveSubject(f"S{i}", D("1"), 30) for i in range(3))
    b = assess(StudentFacts(student_id=uuid4(), term=Days(), recent=Days(), live=three))
    assert b is not None
    assert b.level is Level.HIGH
