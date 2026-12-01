"""School sections: features by stage, codes from names, role fit by stage, and scope."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from app.domain.academics.grade_levels import Stage
from app.domain.academics.sections import (
    Section,
    SectionFeature,
    SectionScope,
    code_from_name,
    default_features,
    parse_features,
)
from app.domain.shared.errors import PermissionDenied, ValidationFailed

EC, PRI, LS, US = (
    Stage.EARLY_CHILDHOOD,
    Stage.PRIMARY,
    Stage.LOWER_SECONDARY,
    Stage.UPPER_SECONDARY,
)
NOW = datetime(2026, 11, 28, tzinfo=UTC)


def test_codes_follow_names() -> None:
    assert code_from_name("Nursery and Primary") == "nursery_and_primary"
    assert code_from_name("  Senior   Secondary! ") == "senior_secondary"
    assert code_from_name("***") == "section"
    assert len(code_from_name("x" * 60)) == 40


def test_boarding_starts_on_only_with_secondary() -> None:
    assert SectionFeature.BOARDING not in default_features({EC, PRI})
    assert SectionFeature.BOARDING in default_features({LS})
    assert SectionFeature.BOARDING in default_features({US})
    assert default_features({LS, US}) == frozenset(SectionFeature)


def test_ai_tutor_starts_off_only_for_early_years_alone() -> None:
    assert SectionFeature.AI_TUTOR not in default_features({EC})
    assert SectionFeature.AI_TUTOR in default_features({EC, PRI})


def test_parse_features_rejects_unknown_names() -> None:
    assert parse_features(["gate", "clinic"]) == {SectionFeature.GATE, SectionFeature.CLINIC}
    with pytest.raises(ValidationFailed):
        parse_features(["gate", "swimming"])


def test_section_lifecycle() -> None:
    section = Section.create(
        tenant_id=uuid4(), name="Nursery and Primary", stages={EC, PRI}, now=NOW
    )
    assert section.code == "nursery_and_primary"
    assert section.has_basic
    assert not section.has_secondary
    assert not section.offers(SectionFeature.BOARDING)

    section.rename("  Junior   School ")
    assert section.name == "Junior School"
    assert section.code == "junior_school"
    with pytest.raises(ValidationFailed):
        section.rename("x" * 61)

    section.stages = frozenset({LS, US})
    assert section.has_secondary
    assert not section.has_basic

    section.set_features({SectionFeature.ATTENDANCE})
    assert section.offers(SectionFeature.ATTENDANCE)
    assert not section.offers(SectionFeature.GRADEBOOK)

    with pytest.raises(ValidationFailed):
        Section.create(tenant_id=uuid4(), name=" ", stages={PRI}, now=NOW)


def test_scope() -> None:
    everything = SectionScope.everything()
    assert everything.covers("ss1")
    assert everything.level_filter() is None

    primary = SectionScope(
        whole_school=False, section_ids=frozenset({uuid4()}), levels=frozenset({"p1", "p2"})
    )
    assert primary.covers("p1")
    assert not primary.covers("jss1")
    assert primary.level_filter() == {"p1", "p2"}
    primary.require("p2")
    with pytest.raises(PermissionDenied) as err:
        primary.require("jss1")
    assert err.value.code == "other_section"

    nobody = SectionScope(whole_school=False, section_ids=frozenset(), levels=frozenset())
    assert not nobody.covers("n1")
    assert nobody.level_filter() == frozenset()
