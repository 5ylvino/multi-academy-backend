from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from app.domain.academics.combinations import (
    Combination,
    check_extra,
    electives_of,
    resolve,
    takers,
)
from app.domain.academics.structure import Subject
from app.domain.shared.errors import ValidationFailed

T = uuid4()
NOW = datetime(2026, 11, 30, tzinfo=UTC)


def _subject(code: str, *, elective: bool = True) -> Subject:
    return Subject.create(
        tenant_id=T, name=code.title(), code=code, grade_level="ss1", elective=elective
    )


def test_combination_cleans_codes_and_name() -> None:
    c = Combination.create(
        tenant_id=T, name="  Pure   Science ", description="", codes=["phy", "CHE", "phy"], now=NOW
    )
    assert c.name == "Pure Science"
    assert c.subject_codes == {"PHY", "CHE"}
    with pytest.raises(ValidationFailed):
        Combination.create(tenant_id=T, name="Empty", description="", codes=[], now=NOW)
    with pytest.raises(ValidationFailed):
        Combination.create(
            tenant_id=T, name="Huge", description="", codes=[f"S{i}" for i in range(16)], now=NOW
        )
    c.update(name=None, description="x", codes=["bio"])
    assert c.subject_codes == {"BIO"}
    assert c.name == "Pure Science"


def test_resolve_uses_this_levels_electives() -> None:
    phy, che, eng = _subject("PHY"), _subject("CHE"), _subject("ENG", elective=False)
    electives = electives_of([phy, che, eng])
    assert set(electives) == {phy.id, che.id}
    science = Combination.create(
        tenant_id=T, name="Science", description="", codes=["PHY", "BIO"], now=NOW
    )
    assert resolve(science, electives) == {phy.id}  # BIO isn't offered at this level
    assert resolve(None, electives) == set()
    assert check_extra([che.id], electives) == {che.id}
    with pytest.raises(ValidationFailed):
        check_extra([eng.id], electives)


def test_takers() -> None:
    a, b = uuid4(), uuid4()
    assert takers(_subject("ENG", elective=False), [a, b], set()) == {a, b}
    assert takers(_subject("LIT"), [a, b], {b, uuid4()}) == {b}
