from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from app.domain.shared.errors import Conflict, PermissionDenied, ValidationFailed
from app.domain.tutoring.recommend import TeacherSignals, matching_specialisations, rank, score
from app.domain.tutoring.tutors import (
    Booking,
    BookingStatus,
    ProfileStatus,
    TutorProfile,
    Where,
)

NOW = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)
MATHS = uuid4()


def _profile(**over: object) -> TutorProfile:
    fields: dict[str, object] = {
        "tenant_id": uuid4(),
        "user_id": uuid4(),
        "headline": "  Calm   maths ",
        "bio": "Ten years.",
        "specialisations": ["Fractions", " fractions ", "WAEC"],
        "subject_ids": {MATHS},
        "levels": {"primary"},
        "fee_minor": 600000,
        "modes": {Where.ONLINE},
        "now": NOW,
    }
    fields.update(over)
    return TutorProfile.create(**fields)  # type: ignore[arg-type]


def _listed() -> TutorProfile:
    p = _profile()
    p.approve(uuid4(), NOW)
    return p


def _booking(profile: TutorProfile | None = None, **over: object) -> Booking:
    fields: dict[str, object] = {
        "profile": profile or _listed(),
        "learner_id": uuid4(),
        "requested_by": uuid4(),
        "subject_id": MATHS,
        "topic": "Fractions",
        "starts_at": NOW + timedelta(days=1),
        "minutes": 45,
        "where": Where.ONLINE,
        "note": "",
        "now": NOW,
    }
    fields.update(over)
    return Booking.request(**fields)  # type: ignore[arg-type]


def test_profile_cleans_and_starts_pending() -> None:
    p = _profile()
    assert p.headline == "Calm maths"
    assert p.specialisations == ("Fractions", "WAEC")
    assert p.status is ProfileStatus.PENDING
    assert not p.bookable


@pytest.mark.parametrize(
    "over",
    [
        {"subject_ids": set()},
        {"levels": {"Not A Code!"}},
        {"modes": set()},
        {"fee_minor": -1},
        {"headline": "  "},
        {"specialisations": [f"S{i}x" for i in range(11)]},
    ],
)
def test_profile_rejects_bad_input(over: dict[str, object]) -> None:
    with pytest.raises(ValidationFailed):
        _profile(**over)


def test_review_lifecycle() -> None:
    p = _profile()
    with pytest.raises(PermissionDenied):
        p.approve(p.user_id, NOW)
    p.approve(uuid4(), NOW)
    assert p.bookable
    with pytest.raises(Conflict):
        p.approve(uuid4(), NOW)
    p.pause(NOW)
    assert not p.bookable
    with pytest.raises(Conflict):
        p.pause(NOW)
    p.resume(NOW)
    with pytest.raises(ValidationFailed):
        p.remove(uuid4(), " ", NOW)
    p.remove(uuid4(), "Fee too high", NOW)
    assert p.status is ProfileStatus.REMOVED
    with pytest.raises(Conflict):
        p.remove(uuid4(), "Again", NOW)
    # Editing sends it back for review.
    p.edit(
        headline="New",
        bio="",
        specialisations=[],
        subject_ids={MATHS},
        levels={"primary"},
        fee_minor=0,
        modes={Where.IN_PERSON},
        now=NOW,
    )
    assert (p.status, p.review_note) == (ProfileStatus.PENDING, None)


def test_booking_prorates_fee_and_checks_rules() -> None:
    b = _booking()
    assert b.fee_minor == 450000
    assert b.ends_at == b.starts_at + timedelta(minutes=45)
    assert b.status is BookingStatus.REQUESTED
    profile = _listed()
    bad: list[dict[str, object]] = [
        {"subject_id": uuid4()},
        {"where": Where.IN_PERSON},
        {"minutes": 20},
        {"minutes": 50},
        {"minutes": 195},
        {"starts_at": NOW + timedelta(minutes=30)},
        {"starts_at": NOW + timedelta(days=61)},
        {"starts_at": datetime(2026, 12, 1, 9, 0)},
        {"learner_id": profile.user_id},
        {"topic": " "},
    ]
    for over in bad:
        with pytest.raises(ValidationFailed):
            _booking(profile, **over)
    profile.pause(NOW)
    with pytest.raises(Conflict):
        _booking(profile)


def test_booking_lifecycle() -> None:
    b = _booking()
    with pytest.raises(Conflict):
        b.finish(attended=True, now=NOW)
    b.accept(NOW)
    with pytest.raises(Conflict):
        b.decline("No", NOW)
    with pytest.raises(Conflict):
        b.finish(attended=True, now=NOW)
    later = b.starts_at + timedelta(minutes=50)
    with pytest.raises(Conflict):
        b.cancel(uuid4(), later)
    b.finish(attended=True, now=later)
    assert b.status is BookingStatus.COMPLETED
    with pytest.raises(ValidationFailed):
        b.rate(6, "", later)
    b.rate(4, "  ", later)
    assert (b.rating, b.review) == (4, None)
    with pytest.raises(Conflict):
        b.rate(5, "", later)


def test_decline_cancel_expire_no_show() -> None:
    d = _booking()
    with pytest.raises(ValidationFailed):
        d.decline("", NOW)
    d.decline("Busy", NOW)
    assert d.status is BookingStatus.DECLINED
    c = _booking()
    who = uuid4()
    c.cancel(who, NOW)
    assert (c.status, c.cancelled_by) == (BookingStatus.CANCELLED, who)
    e = _booking()
    e.expire(NOW)
    assert e.status is BookingStatus.EXPIRED
    with pytest.raises(Conflict):
        e.accept(NOW)
    late = _booking()
    with pytest.raises(Conflict):
        late.accept(late.starts_at)
    n = _booking()
    n.accept(NOW)
    n.finish(attended=False, now=n.starts_at)
    assert n.status is BookingStatus.NO_SHOW
    with pytest.raises(Conflict):
        n.rate(3, "", NOW)


def test_specialisations_match_topic_words() -> None:
    specs = ("Fractions and decimals", "WAEC preparation", "Reading")
    assert matching_specialisations(specs, "Mathematics", "Adding fractions") == [
        "Fractions and decimals"
    ]
    assert matching_specialisations(specs, "English", "of the") == []


def test_score_reasons_and_rank_order() -> None:
    own = TeacherSignals(
        user_id=uuid4(),
        name="Own",
        teaches_learner_class=True,
        teaches_subject_at_level=True,
        effectiveness=6.0,
        result_sheets=2,
    )
    tutor = TeacherSignals(
        user_id=uuid4(),
        name="Tutor",
        specialisations=("Fractions",),
        rating_average=4.8,
        ratings=5,
        listed=True,
        fee_minor=500000,
    )
    level = TeacherSignals(user_id=uuid4(), name="Level", teaches_subject_at_level=True)
    stranger = TeacherSignals(user_id=uuid4(), name="Stranger", specialisations=("Fractions",))
    s = score(own, subject="Mathematics", topic="Fractions")
    assert s.reasons == [
        "Teaches Mathematics to your class",
        "Classes score 6 points above the school average in Mathematics",
    ]
    assert s.score == 30 + 17.5
    t = score(tutor, subject="Mathematics", topic="Fractions")
    assert t.reasons == [
        "Specialises in Fractions",
        "Rated 4.8 out of 5 by 5 families",
        "Taking tutoring bookings",
    ]
    few = score(
        TeacherSignals(user_id=uuid4(), name="Few", rating_average=5.0, ratings=2),
        subject="Mathematics",
        topic="",
    )
    assert few.reasons == []
    ranked = rank([level, stranger, tutor, own], subject="Mathematics", topic="Fractions")
    assert [r.signals.name for r in ranked] == ["Own", "Tutor", "Level"]
    assert len(rank([level] * 9, subject="M", topic="", limit=5)) == 5
