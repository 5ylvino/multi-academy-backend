from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from app.domain.shared.errors import Conflict, RateLimited, ValidationFailed
from app.domain.tutoring.limits import DailyUsage, TutorSettings, check_allowance
from app.domain.tutoring.mastery import Level, Mastery, weakest
from app.domain.tutoring.sessions import (
    CLAIM_TIMEOUT,
    MAX_TURNS,
    Mode,
    PracticeQuestion,
    TutorSession,
    check_message,
)
from app.domain.tutoring.topics import TopicRef, grade_of
from app.domain.tutoring.videos import Candidate, Purpose, VideoPick, check_picks, search_query

NOW = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("name", "grade"),
    [
        ("JSS 1A", "JSS 1"),
        ("js2 Gold", "JSS 2"),
        ("SS3 Science", "SS 3"),
        ("SSS 2", "SS 2"),
        ("P3", "Primary 3"),
        ("Pry. 4B", "Primary 4"),
        ("Primary 6", "Primary 6"),
        ("N2", "Nursery 2"),
        ("KG 1", "KG 1"),
        ("Creche", "Creche"),
    ],
)
def test_grade_drops_the_arm(name: str, grade: str) -> None:
    assert grade_of(name) == grade


def test_topic_key_ignores_case_and_spacing() -> None:
    a = TopicRef.of(grade="JSS 2", subject="Mathematics", topic="  Simultaneous   Equations ")
    b = TopicRef.of(grade="jss 2", subject="mathematics", topic="simultaneous equations")
    assert a.topic == "Simultaneous Equations"
    assert a.key == b.key
    assert len(a.key) == 64
    with pytest.raises(ValidationFailed):
        TopicRef.of(grade="JSS 2", subject="Maths", topic="   ")
    with pytest.raises(ValidationFailed):
        TopicRef.of(grade="JSS 2", subject="Maths", topic="x" * 161)


def test_search_query_adds_the_exam() -> None:
    ref = TopicRef.of(grade="SS 2", subject="Chemistry", topic="Mole concept")
    assert search_query(ref, exam="WAEC") == "Mole concept Chemistry SS 2 WAEC"
    assert search_query(ref, exam=None) == "Mole concept Chemistry SS 2"


def _pick(vid: str, how: str = "Watch it.") -> VideoPick:
    return VideoPick(vid, "t", "c", 300, Purpose.START_HERE, how)


def test_picks_must_be_real_candidates() -> None:
    cands = [Candidate(video_id=v, title="t", channel="c") for v in ("aaaaaaaaaa1", "bbbbbbbbbb2")]
    kept = check_picks(
        [_pick("aaaaaaaaaa1"), _pick("aaaaaaaaaa1"), _pick("zzzzzzzzzz9"), _pick("bbbbbbbbbb2")],
        cands,
    )
    assert [p.video_id for p in kept] == ["aaaaaaaaaa1", "bbbbbbbbbb2"]
    assert kept[0].url == "https://www.youtube.com/watch?v=aaaaaaaaaa1"
    with pytest.raises(ValidationFailed):
        check_picks([_pick("zzzzzzzzzz9")], cands)
    with pytest.raises(ValidationFailed):
        check_picks([_pick("aaaaaaaaaa1", how=" ")], cands)
    assert check_picks([], []) == []
    many = [Candidate(video_id=f"vvvvvvvvvv{i}", title="t", channel="c") for i in range(8)]
    assert len(check_picks([_pick(c.video_id) for c in many], many)) == 5


def _session() -> TutorSession:
    return TutorSession.start(
        tenant_id=uuid4(),
        learner_id=uuid4(),
        started_by=uuid4(),
        topic=TopicRef.of(grade="P 3", subject="Maths", topic="Fractions"),
        school_level="primary",
        subject_id=uuid4(),
        mode=Mode.EXPLAIN,
        now=NOW,
    )


def test_one_reply_at_a_time() -> None:
    s = _session()
    s.claim(NOW)
    with pytest.raises(Conflict) as busy:
        s.claim(NOW + timedelta(seconds=5))
    assert busy.value.code == "tutor_busy"
    # A claim left behind by a crash expires.
    s.claim(NOW + CLAIM_TIMEOUT)
    s.record_exchange(turns=2, input_tokens=100, output_tokens=-5, now=NOW)
    assert (s.turn_count, s.input_tokens, s.output_tokens, s.claimed_at) == (2, 100, 0, None)
    s.turn_count = MAX_TURNS - 1
    with pytest.raises(Conflict) as full:
        s.claim(NOW)
    assert full.value.code == "session_full"
    s.claim(NOW, turns=1)
    s.end()
    with pytest.raises(Conflict) as ended:
        s.claim(NOW)
    assert ended.value.code == "session_ended"
    assert s.claimed_at is None


def test_idle_sessions() -> None:
    s = _session()
    assert not s.idle(NOW + timedelta(hours=1))
    assert s.idle(NOW + timedelta(hours=12))


def test_messages_are_checked() -> None:
    assert check_message("  hi ") == "hi"
    for bad in ("", "   ", "x" * 2001):
        with pytest.raises(ValidationFailed):
            check_message(bad)


def _question(**overrides: object) -> PracticeQuestion:
    args: dict[str, object] = {
        "tenant_id": uuid4(),
        "session_id": uuid4(),
        "learner_id": uuid4(),
        "stem": "2 + 2?",
        "choices": ["3", "4", "5"],
        "answer_index": 1,
        "explanation": "Four.",
        "difficulty": 9,
        "now": NOW,
    }
    args.update(overrides)
    return PracticeQuestion.create(**args)  # type: ignore[arg-type]


def test_practice_questions() -> None:
    q = _question()
    assert q.difficulty == 3
    with pytest.raises(ValidationFailed):
        q.answer(7, NOW)
    assert q.answer(0, NOW) is False
    assert q.answered
    with pytest.raises(Conflict):
        q.answer(1, NOW)
    for bad in (
        {"choices": ["only one"]},
        {"choices": ["a", "a"]},
        {"answer_index": 3},
        {"stem": " "},
    ):
        with pytest.raises(ValidationFailed):
            _question(**bad)


def test_mastery_moves_with_answers() -> None:
    m = Mastery(tenant_id=uuid4(), learner_id=uuid4(), subject="Maths", topic="F", updated_at=NOW)
    assert m.level is Level.NOT_STARTED
    m.record(correct=False, difficulty=1, now=NOW)
    assert (m.score, m.level) == (20.0, Level.LEARNING)
    for _ in range(2):
        m.record(correct=False, difficulty=2, now=NOW)
    assert m.weak
    for _ in range(6):
        m.record(correct=True, difficulty=3, now=NOW)
    assert m.score > 75
    assert m.level is Level.SECURE
    assert (m.attempts, m.correct) == (9, 6)
    strong = Mastery(
        tenant_id=uuid4(), learner_id=uuid4(), subject="Maths", topic="G", updated_at=NOW
    )
    assert weakest([m, strong]) == []


def test_daily_allowance() -> None:
    with pytest.raises(ValidationFailed):
        TutorSettings(daily_messages=4)
    s = TutorSettings(daily_messages=5)
    check_allowance(s, DailyUsage(messages=4))
    with pytest.raises(RateLimited) as hit:
        check_allowance(s, DailyUsage(messages=5))
    assert hit.value.code == "tutor_daily_limit"
