"""Teachers as tutors end to end: profile, review, booking, recommendation, sweep."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from typing import Any

import asyncpg
import httpx
import pytest
from redis.asyncio import Redis

from app.infrastructure.container import Container
from tests.integration.conftest import Mailbox
from tests.integration.helpers import bearer
from tests.integration.test_gradebook import _gradebook_school
from tests.integration.test_payment_proofs_flows import _parent

pytestmark = pytest.mark.integration

T = "/api/v1/tutor"


async def _turn_on(owner_dsn: str) -> None:
    conn = await asyncpg.connect(owner_dsn)
    try:
        await conn.execute(
            "INSERT INTO feature_flags (key, name, default_enabled, updated_at) "
            "VALUES ('tutoring.teachers', 'Teacher tutoring', true, now()) "
            "ON CONFLICT (key) DO UPDATE SET default_enabled = true"
        )
    finally:
        await conn.close()
    redis = Redis.from_url(os.environ["TEST_REDIS_URL"])
    await redis.flushdb()
    await redis.aclose()


async def _shift(owner_dsn: str, booking_id: str, starts_at: datetime) -> None:
    """Move a booking in time, as if the clock had moved on."""
    conn = await asyncpg.connect(owner_dsn)
    try:
        await conn.execute("SELECT set_config('app.rls_bypass', 'on', false)")
        await conn.execute(
            "UPDATE tutor_bookings SET starts_at = $2::timestamptz, "
            "ends_at = $2::timestamptz + make_interval(mins => minutes) WHERE id = $1",
            booking_id,
            starts_at,
        )
    finally:
        await conn.close()


async def _school(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox, slug: str
) -> dict[str, Any]:
    sc = await _gradebook_school(client, container, mailbox, slug)
    sc["parent"] = await _parent(client, container, mailbox, sc, slug)
    return sc


def _at(hours: float) -> str:
    start = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    return (start + timedelta(hours=hours)).isoformat()


async def _titles(client: httpx.AsyncClient, who: dict[str, Any]) -> list[str]:
    r = await client.get("/api/v1/notifications", headers=bearer(who))
    assert r.status_code == 200, r.text
    return [n["title"] for n in r.json()["items"]]


async def test_teacher_tutoring_flow(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox, owner_dsn: str
) -> None:
    sc = await _school(client, container, mailbox, "tutors")
    maths_teacher, director, ada, bola, parent = (
        sc["maths"],
        sc["director"],
        sc["s1"],
        sc["s2"],
        sc["parent"],
    )
    mth = sc["subjects"]["MTH"]
    profile = {
        "headline": "Calm, clear maths",
        "bio": "Ten years teaching primary maths.",
        "specialisations": ["Fractions", "fractions", "Common Entrance"],
        "subject_ids": [mth],
        "fee_minor": 500000,
        "modes": ["in_person", "online"],
    }

    off = await client.put(f"{T}/profile/me", headers=bearer(maths_teacher), json=profile)
    assert off.json()["code"] == "feature_disabled"
    await _turn_on(owner_dsn)

    # Only teaching staff offer tutoring; a student can't.
    assert (
        await client.put(f"{T}/profile/me", headers=bearer(ada), json=profile)
    ).status_code == 403
    assert (await client.get(f"{T}/profile/me", headers=bearer(maths_teacher))).json() is None
    saved = await client.put(f"{T}/profile/me", headers=bearer(maths_teacher), json=profile)
    assert saved.status_code == 200, saved.text
    p = saved.json()
    assert (p["status"], p["levels"], p["specialisations"]) == (
        "pending",
        ["primary"],
        ["Fractions", "Common Entrance"],
    )
    assert p["subjects"][0]["name"] == "Mathematics"
    bad = await client.put(
        f"{T}/profile/me",
        headers=bearer(maths_teacher),
        json={**profile, "subject_ids": [director["user_id"]]},
    )
    assert bad.status_code == 422

    # Families see nothing until a leader lists it; the teacher can't list themselves.
    assert (await client.get(f"{T}/teachers", headers=bearer(ada))).json() == []
    pending = await client.get(f"{T}/teachers?status=pending", headers=bearer(ada))
    assert pending.status_code == 403
    me = maths_teacher["user_id"]
    self_review = await client.post(
        f"{T}/teachers/{me}/review", headers=bearer(maths_teacher), json={"approve": True}
    )
    assert self_review.status_code == 403
    listed = await client.post(
        f"{T}/teachers/{me}/review", headers=bearer(director), json={"approve": True}
    )
    assert listed.status_code == 200, listed.text
    assert listed.json()["status"] == "listed"
    assert "Your tutor profile is listed" in await _titles(client, maths_teacher)
    tutors = (await client.get(f"{T}/teachers?subject_id={mth}", headers=bearer(ada))).json()
    assert [t["user_id"] for t in tutors] == [me]

    # Recommendations: the class's own maths teacher, with reasons.
    rec = await client.get(
        f"{T}/teachers/recommended?subject_id={mth}&topic=Adding%20fractions",
        headers=bearer(ada),
    )
    assert rec.status_code == 200, rec.text
    top = rec.json()[0]
    assert top["user_id"] == me
    assert top["can_book"] is True
    assert "Teaches Mathematics to your class" in top["reasons"]
    assert "Specialises in Fractions" in top["reasons"]
    other = await client.get(
        f"{T}/teachers/recommended?subject_id={mth}&learner_id={ada['user_id']}",
        headers=bearer(bola),
    )
    assert other.status_code == 403

    # Booking: a student books for themselves; a parent for their own child only.
    booking = {
        "tutor_id": me,
        "subject_id": mth,
        "topic": "Adding fractions",
        "starts_at": _at(48),
        "minutes": 90,
        "where": "online",
    }
    made = await client.post(f"{T}/bookings", headers=bearer(ada), json=booking)
    assert made.status_code == 201, made.text
    b = made.json()
    assert (b["status"], b["fee_minor"], b["learner_id"]) == ("requested", 750000, ada["user_id"])
    assert "Tutoring request: Mathematics" in await _titles(client, maths_teacher)
    too_soon = await client.post(
        f"{T}/bookings", headers=bearer(ada), json={**booking, "starts_at": _at(0)}
    )
    assert too_soon.status_code == 422
    not_mine = await client.post(
        f"{T}/bookings",
        headers=bearer(parent),
        json={**booking, "learner_id": bola["user_id"], "starts_at": _at(49)},
    )
    assert not_mine.status_code == 403
    clash = await client.post(
        f"{T}/bookings",
        headers=bearer(parent),
        json={**booking, "learner_id": ada["user_id"], "starts_at": _at(49)},
    )
    assert clash.status_code == 201, clash.text

    # The tutor accepts one; the overlapping one can't also be accepted.
    accept = {"accept": True}
    assert (
        await client.post(f"{T}/bookings/{b['id']}/decision", headers=bearer(ada), json=accept)
    ).status_code == 403
    ok = await client.post(
        f"{T}/bookings/{b['id']}/decision", headers=bearer(maths_teacher), json=accept
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["status"] == "accepted"
    assert "Tutoring confirmed" in await _titles(client, parent)
    double = await client.post(
        f"{T}/bookings/{clash.json()['id']}/decision", headers=bearer(maths_teacher), json=accept
    )
    assert double.json()["code"] == "tutor_double_booked"
    declined = await client.post(
        f"{T}/bookings/{clash.json()['id']}/decision",
        headers=bearer(maths_teacher),
        json={"accept": False, "reason": "I already have Ada then."},
    )
    assert declined.json()["status"] == "declined"

    # Lists: the tutor sees their sessions, the parent their child's, other students nothing.
    mine = await client.get(f"{T}/bookings?as_tutor=true", headers=bearer(maths_teacher))
    assert len(mine.json()["items"]) == 2
    theirs = await client.get(f"{T}/bookings", headers=bearer(parent))
    assert len(theirs.json()["items"]) == 2
    assert (await client.get(f"{T}/bookings", headers=bearer(bola))).json()["items"] == []
    peek = await client.post(f"{T}/bookings/{b['id']}/cancel", headers=bearer(bola))
    assert peek.status_code == 404

    # It can't be finished before it starts; afterwards the tutor records it, the family rates.
    early = await client.post(
        f"{T}/bookings/{b['id']}/finish", headers=bearer(maths_teacher), json={"attended": True}
    )
    assert early.json()["code"] == "booking_not_started"
    await _shift(owner_dsn, b["id"], datetime.now(UTC) - timedelta(hours=2))
    done = await client.post(
        f"{T}/bookings/{b['id']}/finish", headers=bearer(maths_teacher), json={"attended": True}
    )
    assert done.json()["status"] == "completed"
    tutor_rates = await client.post(
        f"{T}/bookings/{b['id']}/rating", headers=bearer(maths_teacher), json={"stars": 5}
    )
    assert tutor_rates.status_code == 403
    rated = await client.post(
        f"{T}/bookings/{b['id']}/rating",
        headers=bearer(parent),
        json={"stars": 5, "review": "Ada finally gets fractions."},
    )
    assert rated.status_code == 200, rated.text
    assert rated.json()["rating"] == 5
    again = await client.post(
        f"{T}/bookings/{b['id']}/rating", headers=bearer(ada), json={"stars": 4}
    )
    assert again.json()["code"] == "already_rated"
    assert (await client.get(f"{T}/teachers", headers=bearer(ada))).json()[0]["ratings"] == 1

    # The sweep expires unanswered requests whose time came, and reminds a day ahead.
    stale = (
        await client.post(
            f"{T}/bookings", headers=bearer(ada), json={**booking, "starts_at": _at(72)}
        )
    ).json()
    soon = (
        await client.post(
            f"{T}/bookings", headers=bearer(ada), json={**booking, "starts_at": _at(96)}
        )
    ).json()
    await client.post(
        f"{T}/bookings/{soon['id']}/decision", headers=bearer(maths_teacher), json=accept
    )
    await _shift(owner_dsn, stale["id"], datetime.now(UTC) - timedelta(minutes=5))
    await _shift(owner_dsn, soon["id"], datetime.now(UTC) + timedelta(hours=20))
    assert await container.use_cases.teacher_tutoring.sweep() == (1, 1)
    assert await container.use_cases.teacher_tutoring.sweep() == (0, 0)
    ada_titles = await _titles(client, ada)
    assert "Tutoring request expired" in ada_titles
    assert "Tutoring soon" in ada_titles or "Tutoring tomorrow" in ada_titles

    # Pausing hides the tutor from families; a takedown needs a reason.
    paused = await client.put(
        f"{T}/profile/me/availability",
        headers=bearer(maths_teacher),
        json={"taking_bookings": False},
    )
    assert paused.json()["status"] == "paused"
    assert (await client.get(f"{T}/teachers", headers=bearer(ada))).json() == []
    no_reason = await client.post(
        f"{T}/teachers/{me}/review", headers=bearer(director), json={"approve": False}
    )
    assert no_reason.status_code == 422
    removed = await client.post(
        f"{T}/teachers/{me}/review",
        headers=bearer(director),
        json={"approve": False, "note": "Fee needs a second look."},
    )
    assert removed.json()["status"] == "removed"

    trail = await client.get("/api/v1/audit-events?limit=100", headers=bearer(director))
    actions = {e["action"] for e in trail.json()["items"]}
    assert {
        "tutoring.profile_saved",
        "tutoring.profile_listed",
        "tutoring.booking_requested",
        "tutoring.booking_accepted",
        "tutoring.booking_declined",
        "tutoring.booking_completed",
        "tutoring.booking_rated",
        "tutoring.booking_expired",
        "tutoring.profile_paused",
        "tutoring.profile_removed",
    } <= actions
