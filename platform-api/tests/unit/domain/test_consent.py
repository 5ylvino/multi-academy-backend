from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from app.domain.consent.slips import Answer, Reply, Slip, SlipKind, SlipStatus
from app.domain.shared.errors import Conflict, ValidationFailed

NOW = datetime(2026, 11, 30, 9, tzinfo=UTC)


def _slip(**kw: object) -> Slip:
    values: dict[str, object] = {
        "tenant_id": uuid4(),
        "school_level": "primary",
        "by": uuid4(),
        "now": NOW,
        "title": "Museum trip",
        "details": "Packed lunch.",
        "kind": SlipKind.TRIP,
        "class_ids": frozenset({uuid4()}),
        "event_on": None,
        "respond_by": NOW + timedelta(days=2),
    }
    values.update(kw)
    return Slip.draft(**values)  # type: ignore[arg-type]


def test_drafting_rules() -> None:
    for bad in (
        {"title": "ab"},
        {"details": " "},
        {"class_ids": frozenset()},
        {"respond_by": NOW - timedelta(minutes=1)},
        {"respond_by": datetime(2026, 12, 2, 9)},
        {"event_on": (NOW - timedelta(days=3)).date()},
    ):
        with pytest.raises(ValidationFailed):
            _slip(**bad)


def test_slip_lifecycle_and_reminders() -> None:
    slip = _slip()
    with pytest.raises(Conflict):
        slip.close(NOW)
    with pytest.raises(Conflict):
        slip.note_reminder(NOW)
    slip.send(NOW)
    assert slip.status is SlipStatus.OPEN
    assert slip.accepting(NOW)
    assert not slip.accepting(NOW + timedelta(days=3))
    with pytest.raises(Conflict):
        slip.send(NOW)
    slip.note_reminder(NOW)
    with pytest.raises(Conflict) as err:
        slip.note_reminder(NOW + timedelta(hours=2))
    assert err.value.code == "reminded_recently"
    slip.note_reminder(NOW + timedelta(hours=21))
    slip.close(NOW)
    with pytest.raises(Conflict):
        slip.cancel(NOW)
    draft = _slip()
    draft.cancel(NOW)
    assert draft.status is SlipStatus.CANCELLED


def test_reply_changes() -> None:
    reply = Reply(slip_id=uuid4(), student_id=uuid4(), class_id=uuid4())
    parent = uuid4()
    reply.give(agree=True, by=parent, note="  ", now=NOW)
    assert (reply.answer, reply.note, reply.changes) == (Answer.GIVEN, None, 1)
    reply.give(agree=False, by=parent, note="Unwell", now=NOW)
    assert (reply.answer, reply.changes) == (Answer.DECLINED, 2)
    with pytest.raises(ValidationFailed):
        reply.give(agree=True, by=parent, note="x" * 501, now=NOW)
