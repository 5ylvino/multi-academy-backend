"""The AI tutor end to end, with a scripted model and video search."""

from __future__ import annotations

import asyncio
import os
from typing import Any

import asyncpg
import httpx
import pytest
from redis.asyncio import Redis

from app.infrastructure.container import Container
from tests.fakes.tutor import FakeTutorModel, FakeVideoSearch
from tests.integration.conftest import Mailbox
from tests.integration.helpers import bearer
from tests.integration.test_gradebook import _gradebook_school
from tests.integration.test_payment_proofs_flows import _parent

pytestmark = pytest.mark.integration

T = "/api/v1/tutor"


async def _turn_on(owner_dsn: str) -> None:
    """Switch the flag on for everyone, as the owner would, and drop the cached flag values."""
    conn = await asyncpg.connect(owner_dsn)
    try:
        # Test setup empties the flag table, so the flag the migration seeds is added back here.
        await conn.execute(
            "INSERT INTO feature_flags (key, name, default_enabled, updated_at) "
            "VALUES ('ai.tutor', 'AI tutor', true, now()) "
            "ON CONFLICT (key) DO UPDATE SET default_enabled = true"
        )
    finally:
        await conn.close()
    redis = Redis.from_url(os.environ["TEST_REDIS_URL"])
    await redis.flushdb()
    await redis.aclose()


async def _school(
    client: httpx.AsyncClient,
    container: Container,
    mailbox: Mailbox,
    slug: str,
    *,
    consent: bool = True,
) -> dict[str, Any]:
    """With ``consent``, Ada's parent has agreed to the tutor (NDPA: she is a child)."""
    sc = await _gradebook_school(client, container, mailbox, slug)
    sc["parent"] = await _parent(client, container, mailbox, sc, slug)
    if consent:
        given = await client.post(
            f"/api/v1/privacy/students/{sc['s1']['user_id']}/consents",
            headers=bearer(sc["parent"]),
            json={"purpose": "ai_tutor"},
        )
        assert given.status_code == 201, given.text
    return sc


async def test_tutor_session_round_trip(
    client: httpx.AsyncClient,
    container: Container,
    mailbox: Mailbox,
    owner_dsn: str,
    tutor_model: FakeTutorModel,
    video_search: FakeVideoSearch,
) -> None:
    sc = await _school(client, container, mailbox, "tutor", consent=False)
    ada, teacher, maths = sc["s1"], sc["teacher"], sc["subjects"]["MTH"]
    body = {"subject_id": maths, "topic": "  Adding   fractions ", "mode": "explain"}

    # Off until the owner turns the feature on (unknown flags fail closed).
    off = await client.post(f"{T}/sessions", headers=bearer(ada), json=body)
    assert off.json()["code"] == "feature_disabled"
    await _turn_on(owner_dsn)

    # Only students (and parents) learn, and only in their class's subjects.
    staff = await client.post(f"{T}/sessions", headers=bearer(teacher), json=body)
    assert staff.status_code == 403
    # Ada is a child: nothing goes to the model until her parent agrees.
    no_consent = await client.post(f"{T}/sessions", headers=bearer(ada), json=body)
    assert no_consent.status_code == 403
    assert no_consent.json()["code"] == "guardian_consent_required"
    assert tutor_model.calls == []
    agreed = await client.post(
        f"/api/v1/privacy/students/{ada['user_id']}/consents",
        headers=bearer(sc["parent"]),
        json={"purpose": "ai_tutor"},
    )
    assert agreed.status_code == 201, agreed.text
    other = await client.post(
        f"{T}/sessions", headers=bearer(ada), json={**body, "subject_id": sc["director"]["user_id"]}
    )
    assert other.status_code == 422, other.text

    started = await client.post(f"{T}/sessions", headers=bearer(ada), json=body)
    assert started.status_code == 201, started.text
    s = started.json()
    assert (s["grade"], s["subject"], s["topic"], s["status"]) == (
        "Primary 3",
        "Mathematics",
        "Adding fractions",
        "open",
    )
    assert [t["speaker"] for t in s["turns"]] == ["learner", "tutor"]
    assert s["turns"][0]["text"] == "I'd like to learn about Adding fractions."
    system = tutor_model.calls[0]["system"]
    assert "Primary 3" in system
    assert "Ada" in system
    assert "Mathematics: Adding fractions" in system
    # Videos come with the session: real candidates only, in order, with how-to-use notes.
    videos = s["videos"]
    assert [p["video_id"] for p in videos["picks"]] == ["aaaaaaaaaa1", "bbbbbbbbbb2", "cccccccccc3"]
    assert videos["picks"][0]["purpose"] == "start_here"
    assert videos["picks"][0]["how_to_use"].startswith("Watch video 1")
    assert videos["picks"][0]["embed_url"].endswith("/embed/aaaaaaaaaa1")
    assert videos["intro"]
    assert video_search.queries == ["Adding fractions Mathematics Primary 3"]
    sid = s["id"]

    # Conversation: the history goes to the model, starting with the learner.
    sent = await client.post(
        f"{T}/sessions/{sid}/messages", headers=bearer(ada), json={"text": "Why a common base?"}
    )
    assert sent.status_code == 200, sent.text
    assert [(t["seq"], t["speaker"]) for t in sent.json()["turns"]] == [
        (3, "learner"),
        (4, "tutor"),
    ]
    convo = tutor_model.calls[-1]["conversation"]
    assert [c.role for c in convo] == ["user", "assistant", "user"]
    assert convo[-1].text == "Why a common base?"
    blank = await client.post(
        f"{T}/sessions/{sid}/messages", headers=bearer(ada), json={"text": " "}
    )
    assert blank.status_code == 422

    # Practice: the answer stays hidden until the learner answers, once.
    q = await client.post(f"{T}/sessions/{sid}/questions", headers=bearer(ada))
    assert q.status_code == 201, q.text
    question = q.json()
    assert question["answer_index"] is None
    assert question["explanation"] is None
    assert question["difficulty"] == 1
    wrong = await client.post(
        f"{T}/sessions/{sid}/questions/{question['id']}/answer",
        headers=bearer(ada),
        json={"choice": 0},
    )
    assert wrong.status_code == 200, wrong.text
    w = wrong.json()
    assert (w["correct"], w["answer_index"], w["mastery_level"]) == (False, 1, "learning")
    assert w["feedback"]["text"].startswith("Not quite. The answer is B) 4.")
    again = await client.post(
        f"{T}/sessions/{sid}/questions/{question['id']}/answer",
        headers=bearer(ada),
        json={"choice": 1},
    )
    assert again.json()["code"] == "already_answered"
    q2 = (await client.post(f"{T}/sessions/{sid}/questions", headers=bearer(ada))).json()
    right = await client.post(
        f"{T}/sessions/{sid}/questions/{q2['id']}/answer", headers=bearer(ada), json={"choice": 1}
    )
    assert right.json()["correct"] is True
    assert right.json()["mastery_score"] > w["mastery_score"]

    # The whole session reads back in order, with answered questions revealed.
    full = (await client.get(f"{T}/sessions/{sid}", headers=bearer(ada))).json()
    assert [t["seq"] for t in full["turns"]] == list(range(1, len(full["turns"]) + 1))
    assert full["turn_count"] == len(full["turns"]) == 10
    assert full["questions"][0]["answer_index"] == 1

    # Parents tutor their own child only; other learners and unrelated staff see nothing.
    parent, bola = sc["parent"], sc["s2"]
    need_child = await client.post(f"{T}/sessions", headers=bearer(parent), json=body)
    assert need_child.status_code == 422
    not_mine = await client.post(
        f"{T}/sessions", headers=bearer(parent), json={**body, "learner_id": bola["user_id"]}
    )
    assert not_mine.status_code == 403
    for_child = await client.post(
        f"{T}/sessions", headers=bearer(parent), json={**body, "learner_id": ada["user_id"]}
    )
    assert for_child.status_code == 201, for_child.text
    assert len(video_search.queries) == 1  # the topic's videos were reused
    assert (await client.get(f"{T}/sessions/{sid}", headers=bearer(bola))).status_code == 404
    assert (
        await client.get(f"{T}/progress?learner_id={ada['user_id']}", headers=bearer(bola))
    ).status_code == 403

    # Progress: the learner, their parent and their teachers see mastery.
    for who in (ada, parent, teacher):
        prog = await client.get(f"{T}/progress?learner_id={ada['user_id']}", headers=bearer(who))
        assert prog.status_code == 200, prog.text
        topics = prog.json()["topics"]
        assert [(m["topic"], m["attempts"], m["correct"]) for m in topics] == [
            ("Adding fractions", 2, 1)
        ]
    mine = (await client.get(f"{T}/progress", headers=bearer(ada))).json()
    assert mine["messages_today"] == 5
    assert mine["sessions_this_week"] == 2
    listed = (await client.get(f"{T}/sessions", headers=bearer(ada))).json()["items"]
    assert len(listed) == 2

    # Leaders set the allowance; the learner then runs out for the day.
    settings = {"daily_messages": 5, "parents_may_use": True}
    assert (
        await client.put(f"{T}/settings", headers=bearer(teacher), json=settings)
    ).status_code == 403
    set_ = await client.put(f"{T}/settings", headers=bearer(sc["director"]), json=settings)
    assert set_.status_code == 200, set_.text
    capped = await client.post(
        f"{T}/sessions/{sid}/messages", headers=bearer(ada), json={"text": "One more?"}
    )
    assert capped.status_code == 429
    assert capped.json()["code"] == "tutor_daily_limit"
    usage = (await client.get(f"{T}/usage", headers=bearer(sc["director"]))).json()
    assert (usage["learners"], usage["messages"]) == (1, 5)
    assert usage["input_tokens"] > 0
    trail = (
        await client.get(
            "/api/v1/audit-events?action=tutoring.settings_changed",
            headers=bearer(sc["director"]),
        )
    ).json()["items"]
    assert trail[0]["details"]["after"]["daily_messages"] == 5

    # The topic's videos are one shared guide, found once; staff who reach the student see them.
    topic_videos = await client.get(
        f"{T}/videos",
        headers=bearer(ada),
        params={"subject_id": maths, "topic": "adding FRACTIONS"},
    )
    assert topic_videos.status_code == 200, topic_videos.text
    assert topic_videos.json()["picks"][0]["video_id"] == "aaaaaaaaaa1"
    assert (
        await client.get(f"{T}/sessions/{sid}/videos", headers=bearer(teacher))
    ).status_code == 200
    assert (await client.get(f"{T}/sessions/{sid}/videos", headers=bearer(bola))).status_code == 404
    assert len(video_search.queries) == 1
    got = (await client.get(f"{T}/settings", headers=bearer(sc["director"]))).json()
    assert got == settings

    # Ending a session closes it.
    await client.put(
        f"{T}/settings",
        headers=bearer(sc["director"]),
        json={"daily_messages": 100, "parents_may_use": False},
    )
    ended = await client.post(f"{T}/sessions/{sid}/end", headers=bearer(ada))
    assert ended.json()["status"] == "ended"
    late = await client.post(
        f"{T}/sessions/{sid}/messages", headers=bearer(ada), json={"text": "Hello?"}
    )
    assert late.json()["code"] == "session_ended"
    no_parents = await client.post(
        f"{T}/sessions", headers=bearer(parent), json={**body, "learner_id": ada["user_id"]}
    )
    assert no_parents.status_code == 403

    # Withdrawing consent can erase the conversations; the tutor then waits for consent again.
    erased = await client.post(
        f"/api/v1/privacy/students/{ada['user_id']}/consents/ai_tutor/withdraw",
        headers=bearer(parent),
        json={"erase": True},
    )
    assert erased.status_code == 200, erased.text
    assert erased.json()["erased_sessions"] == 2
    assert (await client.get(f"{T}/sessions", headers=bearer(ada))).json()["items"] == []
    blocked = await client.post(f"{T}/sessions", headers=bearer(ada), json=body)
    assert blocked.json()["code"] == "guardian_consent_required"


async def test_tutor_failures_and_busy_sessions(
    client: httpx.AsyncClient,
    container: Container,
    mailbox: Mailbox,
    owner_dsn: str,
    tutor_model: FakeTutorModel,
    video_search: FakeVideoSearch,
) -> None:
    sc = await _school(client, container, mailbox, "tutorfail")
    await _turn_on(owner_dsn)
    ada, maths = sc["s1"], sc["subjects"]["MTH"]
    video_search.empty = True
    body = {"subject_id": maths, "topic": "Place value", "mode": "practise"}
    s = (await client.post(f"{T}/sessions", headers=bearer(ada), json=body)).json()
    # No videos found: the learner gets search phrases instead.
    assert s["videos"]["picks"] == []
    assert len(s["videos"]["search_phrases"]) == 3
    sid = s["id"]

    # The model fails: an honest error, and nothing is stored or counted.
    tutor_model.fail = True
    down = await client.post(
        f"{T}/sessions/{sid}/messages", headers=bearer(ada), json={"text": "Hi"}
    )
    assert down.status_code == 502
    assert down.json()["code"] == "provider_unavailable"
    tutor_model.fail = False
    back = await client.post(
        f"{T}/sessions/{sid}/messages", headers=bearer(ada), json={"text": "Hi"}
    )
    assert back.status_code == 200, back.text
    assert back.json()["turns"][0]["seq"] == 3

    # Two quick taps: one reply at a time.
    tutor_model.delay = 0.3
    first, second = await asyncio.gather(
        client.post(f"{T}/sessions/{sid}/messages", headers=bearer(ada), json={"text": "A"}),
        client.post(f"{T}/sessions/{sid}/messages", headers=bearer(ada), json={"text": "B"}),
    )
    codes = sorted([first.status_code, second.status_code])
    assert codes == [200, 409]
    busy = first if first.status_code == 409 else second
    assert busy.json()["code"] == "tutor_busy"
    tutor_model.delay = 0

    # A declined reply is shown as a gentle redirect, not an error.
    tutor_model.decline = True
    redirect = await client.post(
        f"{T}/sessions/{sid}/messages", headers=bearer(ada), json={"text": "Something off-topic"}
    )
    assert redirect.json()["turns"][1]["text"] == "Let's get back to the topic."

    # If the model is down when a session starts, it isn't left open.
    tutor_model.decline = False
    tutor_model.fail = True
    failed = await client.post(
        f"{T}/sessions", headers=bearer(ada), json={**body, "topic": "Rounding"}
    )
    assert failed.status_code == 502
    sessions = (await client.get(f"{T}/sessions?status=open", headers=bearer(ada))).json()
    assert [x["topic"] for x in sessions["items"]] == ["Place value"]

    # A section that switches the tutor off stops new sessions there.
    tutor_model.fail = False
    d = sc["director"]
    sections = (await client.get("/api/v1/academics/sections", headers=bearer(d))).json()
    primary = next(x for x in sections if x["name"] == "Primary")
    assert "ai_tutor" in primary["features"]
    off = await client.put(
        f"/api/v1/academics/sections/{primary['id']}/features",
        headers=bearer(d),
        json={"features": [f for f in primary["features"] if f != "ai_tutor"]},
    )
    assert off.status_code == 200, off.text
    blocked = await client.post(f"{T}/sessions", headers=bearer(ada), json=body)
    assert blocked.json()["code"] == "section_feature_off"
