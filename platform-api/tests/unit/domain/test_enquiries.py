from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from app.domain.enquiries.enquiry import Enquiry, EnquiryKind, EnquiryStatus, reference_for
from app.domain.shared.errors import InvalidStateTransition, ValidationFailed

NOW = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


def _enquiry(**overrides: object) -> Enquiry:
    fields: dict[str, object] = {
        "id": uuid4(),
        "number": 42,
        "kind": EnquiryKind.DEMO,
        "name": "  Adaeze   Okafor ",
        "email": "Adaeze@Greenfield.NG",
        "phone": "",
        "organization": "Greenfield\x07 College",
        "message": "Line one\nLine two  ",
        "now": NOW,
    }
    fields.update(overrides)
    return Enquiry.submit(**fields)  # type: ignore[arg-type]


def test_submit_cleans_input() -> None:
    e = _enquiry()
    assert e.reference == "REQ-000042" == reference_for(42)
    assert e.name == "Adaeze Okafor"
    assert e.email == "adaeze@greenfield.ng"
    assert e.organization == "Greenfield College"
    assert e.message == "Line one\nLine two"
    assert e.status is EnquiryStatus.NEW


@pytest.mark.parametrize(
    ("field", "value"),
    [("name", " "), ("organization", ""), ("phone", "ring me"), ("message", "x" * 2001)],
)
def test_submit_rejects_bad_fields(field: str, value: str) -> None:
    with pytest.raises(ValidationFailed) as err:
        _enquiry(**{field: value})
    assert err.value.details["field"] == field


def test_status_moves_forward_and_reopens_but_never_back_to_new() -> None:
    actor = uuid4()
    e = _enquiry().update(status=EnquiryStatus.CONTACTED, note="Called", actor_id=actor, now=NOW)
    assert (e.status, e.note, e.updated_by) == (EnquiryStatus.CONTACTED, "Called", actor)
    with pytest.raises(InvalidStateTransition):
        e.update(status=EnquiryStatus.NEW, note=None, actor_id=actor, now=NOW)
    closed = e.update(status=EnquiryStatus.CLOSED, note=None, actor_id=actor, now=NOW)
    assert closed.note == "Called"
    assert (
        closed.update(status=EnquiryStatus.CONTACTED, note=None, actor_id=actor, now=NOW).status
        is EnquiryStatus.CONTACTED
    )
    # The same status again is a no-op, not an error.
    assert closed.update(status=EnquiryStatus.CLOSED, note="", actor_id=actor, now=NOW).note == ""
