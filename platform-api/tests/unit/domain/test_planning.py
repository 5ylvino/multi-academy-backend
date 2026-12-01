from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import uuid4

import pytest

from app.domain.academics.promotion import (
    Outcome,
    Promotion,
    check_pass_mark,
    session_average,
    suggest,
)
from app.domain.planning.calendar import CalendarEvent, EventCategory
from app.domain.planning.lesson_notes import LessonNote, NoteStatus
from app.domain.planning.timetable import Period, check_week, hhmm, meeting_link, minutes
from app.domain.shared.errors import Conflict, ValidationFailed

NOW = datetime(2026, 11, 30, 9, tzinfo=UTC)


def _period(day: int, start: str, end: str, **kw: object) -> Period:
    values: dict[str, object] = {"subject_id": None, "teacher_id": None, "label": "Lesson"}
    values.update(kw)
    return Period.new(day=day, start=start, end=end, room=None, **values)  # type: ignore[arg-type]


def test_times_and_periods() -> None:
    assert (minutes("08:30"), hhmm(510)) == (510, "08:30")
    for bad in ("8:30", "24:00", "12:60"):
        with pytest.raises(ValidationFailed):
            minutes(bad)
    with pytest.raises(ValidationFailed):
        _period(8, "08:00", "09:00")
    with pytest.raises(ValidationFailed):
        _period(1, "09:00", "09:00")
    with pytest.raises(ValidationFailed):
        _period(1, "07:00", "11:30")
    with pytest.raises(ValidationFailed):
        _period(1, "08:00", "09:00", label="  ")
    with pytest.raises(ValidationFailed):
        _period(1, "08:00", "09:00", teacher_id=uuid4())
    a, b = _period(1, "08:00", "08:40"), _period(1, "08:40", "09:20")
    assert not a.overlaps(b)
    check_week([a, b, _period(2, "08:00", "08:40")])
    with pytest.raises(Conflict) as err:
        check_week([a, b, _period(1, "09:00", "09:30")])
    assert err.value.code == "periods_overlap"


def _event(**kw: object) -> CalendarEvent:
    values: dict[str, object] = {
        "tenant_id": uuid4(),
        "title": "Open day",
        "description": None,
        "category": EventCategory.EVENT,
        "starts_on": date(2026, 12, 4),
        "ends_on": None,
        "start_time": None,
        "end_time": None,
        "levels": frozenset(),
        "by": uuid4(),
        "now": NOW,
    }
    values.update(kw)
    return CalendarEvent.new(**values)  # type: ignore[arg-type]


def test_calendar_events() -> None:
    whole = _event()
    assert whole.ends_on == whole.starts_on
    assert whole.for_levels(frozenset({"primary"}))
    assert whole.for_levels(frozenset())
    primary = _event(levels=frozenset({"primary"}), start_time="09:00", end_time="12:00")
    assert (primary.start_time, primary.end_time) == (540, 720)
    assert not primary.for_levels(frozenset({"secondary"}))
    assert primary.for_levels(None)
    for bad in (
        {"title": "x"},
        {"ends_on": date(2026, 12, 1)},
        {"ends_on": date(2027, 6, 1)},
        {"levels": frozenset({"Not A Code!"})},
        {"start_time": "09:00"},
        {"start_time": "10:00", "end_time": "09:00"},
    ):
        with pytest.raises(ValidationFailed):
            _event(**bad)
    whole.cancel(NOW)
    with pytest.raises(Conflict):
        whole.change(
            title="Open day",
            description=None,
            category=EventCategory.EVENT,
            starts_on=whole.starts_on,
            ends_on=None,
            start_time=None,
            end_time=None,
            levels=frozenset(),
            now=NOW,
        )


def test_lesson_note_flow() -> None:
    author, head = uuid4(), uuid4()
    note = LessonNote.draft(
        tenant_id=uuid4(),
        class_id=uuid4(),
        subject_id=uuid4(),
        term_id=uuid4(),
        week=3,
        topic="Fractions",
        objectives=None,
        content="Halves",
        resources=None,
        by=author,
        now=NOW,
    )
    with pytest.raises(Conflict):
        note.review(approve=True, comment=None, by=head, now=NOW)
    note.submit(NOW)
    with pytest.raises(Conflict) as own:
        note.review(approve=True, comment=None, by=author, now=NOW)
    assert own.value.code == "own_note"
    with pytest.raises(ValidationFailed):
        note.review(approve=False, comment=" ", by=head, now=NOW)
    note.review(approve=False, comment="More practice", by=head, now=NOW)
    assert note.status is NoteStatus.RETURNED
    note.edit(
        topic="Fractions", objectives=None, content="Halves and quarters", resources=None, now=NOW
    )
    note.submit(NOW)
    note.review(approve=True, comment=None, by=head, now=NOW)
    assert (note.status, note.version) == (NoteStatus.APPROVED, 6)
    with pytest.raises(Conflict):
        note.edit(topic="x", objectives=None, content="y", resources=None, now=NOW)
    with pytest.raises(ValidationFailed):
        LessonNote.draft(
            tenant_id=uuid4(),
            class_id=uuid4(),
            subject_id=uuid4(),
            term_id=uuid4(),
            week=21,
            topic="x",
            objectives=None,
            content="y",
            resources=None,
            by=author,
            now=NOW,
        )


def test_promotion_rules() -> None:
    assert session_average([]) is None
    assert session_average([Decimal("74.50"), Decimal("75.00"), Decimal("60")]) == Decimal("69.83")
    assert suggest(Decimal("50"), Decimal("50")) is Outcome.PROMOTE
    assert suggest(Decimal("49.99"), Decimal("50")) is Outcome.REPEAT
    assert suggest(None, Decimal("50")) is None
    with pytest.raises(ValidationFailed):
        check_pass_mark(Decimal("101"))
    here, there = uuid4(), uuid4()

    def decide(outcome: Outcome, to: object) -> Promotion:
        return Promotion.decide(
            tenant_id=uuid4(),
            student_id=uuid4(),
            from_session_id=uuid4(),
            from_class_id=here,
            outcome=outcome,
            to_session_id=uuid4(),
            to_class_id=to,  # type: ignore[arg-type]
            average=None,
            note=None,
            by=uuid4(),
            now=NOW,
        )

    assert decide(Outcome.PROMOTE, there).to_class_id == there
    assert decide(Outcome.REPEAT, here).outcome.enrols
    assert not decide(Outcome.GRADUATE, None).outcome.enrols
    for outcome, to in (
        (Outcome.PROMOTE, None),
        (Outcome.PROMOTE, here),
        (Outcome.REPEAT, there),
        (Outcome.LEAVE, there),
    ):
        with pytest.raises(ValidationFailed):
            decide(outcome, to)
    record = decide(Outcome.PROMOTE, there)
    record.enrolment_id = uuid4()
    record.redecide(
        outcome=Outcome.LEAVE, to_class_id=None, average=None, note="Moved", by=uuid4(), now=NOW
    )
    assert (record.enrolment_id, record.version, record.note) == (None, 2, "Moved")


def _p(start: str, end: str, *, subject: object = None, parallel: bool = False) -> Period:
    return Period.new(
        day=2,
        start=start,
        end=end,
        subject_id=subject,  # type: ignore[arg-type]
        teacher_id=None,
        label=None if subject else "Assembly",
        room=None,
        parallel=parallel,
    )


def test_electives_share_a_block_but_not_with_core() -> None:
    lit, bio, mth = uuid4(), uuid4(), uuid4()
    check_week(
        [
            _p("10:00", "10:40", subject=lit, parallel=True),
            _p("10:00", "10:40", subject=bio, parallel=True),
        ]
    )
    with pytest.raises(Conflict):
        check_week(
            [_p("10:00", "10:40", subject=lit, parallel=True), _p("10:20", "11:00", subject=mth)]
        )
    with pytest.raises(Conflict):  # the same elective twice at once
        check_week(
            [
                _p("10:00", "10:40", subject=lit, parallel=True),
                _p("10:30", "11:00", subject=lit, parallel=True),
            ]
        )
    with pytest.raises(ValidationFailed):
        _p("10:00", "10:40", parallel=True)


@pytest.mark.parametrize(
    "url",
    [
        "https://zoom.us/j/1",
        "https://us02web.zoom.us/j/1?pwd=x",
        "https://meet.google.com/abc-defg-hij",
        "https://teams.microsoft.com/l/meetup-join/x",
    ],
)
def test_meeting_links_allowed(url: str) -> None:
    assert meeting_link(f"  {url} ") == url


@pytest.mark.parametrize(
    "url",
    [
        "http://zoom.us/j/1",
        "https://zoom.us.evil.com/j/1",
        "https://evilzoom.us/j/1",
        "https://user:pw@zoom.us/j/1",
        "https://zoom.us:8443/j/1",
        "https://zoom.us:99999/j/1",
        "javascript:alert(1)",
        "https://zoom.us/j/1 x",
        "https://zoom.us/" + "a" * 500,
    ],
)
def test_meeting_links_refused(url: str) -> None:
    with pytest.raises(ValidationFailed):
        meeting_link(url)


def test_blank_meeting_link_is_none() -> None:
    assert meeting_link("  ") is None
    assert meeting_link(None) is None
