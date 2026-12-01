from __future__ import annotations

from datetime import UTC, date, datetime
from uuid import uuid4

import pytest

from app.domain.identity.admission import CONTINUOUS, AdmissionPattern, YearStyle
from app.domain.privacy.consent import ConsentMethod, ConsentPurpose, DataConsent, is_child
from app.domain.privacy.retention import RetentionSettings
from app.domain.shared.errors import Conflict, ValidationFailed

NOW = datetime(2026, 11, 30, tzinfo=UTC)


def test_default_pattern_matches_the_familiar_format() -> None:
    p = AdmissionPattern()
    assert p.format(2026, 42) == "2026/0042"
    assert p.counter_key(2026) == 2026


@pytest.mark.parametrize(
    ("changes", "year", "number", "expected"),
    [
        ({"prefix": "ghs"}, 2026, 7, "GHS/2026/0007"),
        ({"year": YearStyle.SHORT, "separator": "-", "digits": 3}, 2027, 157, "27-157"),
        (
            {"year": YearStyle.NONE, "restart_yearly": False, "separator": "", "digits": 5},
            2026,
            731,
            "00731",
        ),
        ({"prefix": "A1", "year": YearStyle.NONE, "restart_yearly": False}, 2026, 12, "A1/0012"),
    ],
)
def test_pattern_formats(changes: dict[str, object], year: int, number: int, expected: str) -> None:
    assert AdmissionPattern().changed(**changes).format(year, number) == expected  # type: ignore[arg-type]


def test_a_running_sequence_has_one_counter() -> None:
    p = AdmissionPattern().changed(restart_yearly=False)
    assert p.counter_key(2026) == p.counter_key(2030) == CONTINUOUS


@pytest.mark.parametrize(
    "changes",
    [
        {"prefix": "toolongpx"},
        {"prefix": "G-1"},
        {"separator": "."},
        {"digits": 2},
        {"digits": 7},
        {"year": YearStyle.NONE},  # still restarting yearly
        {"prefix": "GHS", "separator": ""},  # runs into the year
    ],
)
def test_bad_patterns(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationFailed):
        AdmissionPattern().changed(**changes)  # type: ignore[arg-type]


def test_restart_needs_year_code() -> None:
    with pytest.raises(ValidationFailed) as err:
        AdmissionPattern().changed(year=YearStyle.NONE)
    assert err.value.code == "restart_needs_year"


@pytest.mark.parametrize(
    ("born", "child"),
    [
        (None, True),
        (date(2008, 12, 1), True),  # 18 tomorrow
        (date(2008, 11, 30), False),  # 18 today
        (date(2000, 1, 1), False),
    ],
)
def test_who_is_a_child(born: date | None, child: bool) -> None:
    assert is_child(born, date(2026, 11, 30)) is child


def _consent(method: ConsentMethod, note: str | None) -> DataConsent:
    return DataConsent.give(
        tenant_id=uuid4(),
        student_id=uuid4(),
        purpose=ConsentPurpose.AI_TUTOR,
        method=method,
        given_by=uuid4(),
        note=note,
        now=NOW,
    )


def test_consent_lifecycle() -> None:
    c = _consent(ConsentMethod.IN_APP, "  ")
    assert c.active
    assert c.note is None
    by = uuid4()
    c.withdraw(by=by, now=NOW)
    assert (c.active, c.withdrawn_by) == (False, by)
    with pytest.raises(Conflict):
        c.withdraw(by=by, now=NOW)


def test_paper_consent_needs_a_note() -> None:
    with pytest.raises(ValidationFailed):
        _consent(ConsentMethod.PAPER, None)
    with pytest.raises(ValidationFailed):
        _consent(ConsentMethod.PAPER, "x" * 281)
    assert _consent(ConsentMethod.PAPER, " Form  in file ").note == "Form in file"


def test_retention_bounds() -> None:
    s = RetentionSettings().changed(read_notification_days=30)
    assert (s.tutor_conversation_days, s.read_notification_days) == (365, 30)
    for bad in ({"tutor_conversation_days": 29}, {"read_notification_days": 731}):
        with pytest.raises(ValidationFailed):
            RetentionSettings().changed(**bad)
