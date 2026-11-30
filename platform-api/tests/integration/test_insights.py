"""School insights end to end: comment drafts before release, students at risk after."""

from __future__ import annotations

import os
from datetime import date, timedelta
from typing import Any

import asyncpg
import httpx
import pytest
from redis.asyncio import Redis

from app.infrastructure.container import Container
from tests.fakes.tutor import FakeTutorModel
from tests.integration.conftest import Mailbox
from tests.integration.helpers import bearer
from tests.integration.test_gradebook import AS, _gradebook_school
from tests.integration.test_results import _approved

pytestmark = pytest.mark.integration

INS = "/api/v1/insights"
FAILING = {"s1": (8, 12, 14, 50), "s2": (2, 3, 3, 20)}  # Ada 84, Bola 28


async def _flags(owner_dsn: str, **flags: bool) -> None:
    conn = await asyncpg.connect(owner_dsn)
    try:
        for key, on in flags.items():
            await conn.execute(
                "INSERT INTO feature_flags (key, name, default_enabled, updated_at) "
                "VALUES ($1, $1, $2, now()) "
                "ON CONFLICT (key) DO UPDATE SET default_enabled = $2",
                key.replace("__", "."),
                on,
            )
    finally:
        await conn.close()
    redis = Redis.from_url(os.environ["TEST_REDIS_URL"])
    await redis.flushdb()
    await redis.aclose()


async def _attendance(owner_dsn: str, sc: dict[str, Any], who: str, statuses: list[str]) -> None:
    """Marks for the last school days, most recent last."""
    conn = await asyncpg.connect(owner_dsn)
    try:
        await conn.execute("SELECT set_config('app.rls_bypass', 'on', false)")
        today = date.today()
        for i, status in enumerate(reversed(statuses), start=1):
            await conn.execute(
                """
                INSERT INTO attendance_student_marks
                  (tenant_id, day, id, class_id, session_id, student_id, status, marked_by,
                   marked_at)
                SELECT t.tenant_id, $2::date, gen_random_uuid(), $3, t.session_id, $4, $5, $6,
                       now()
                FROM academic_terms t WHERE t.id = $1
                """,
                sc["term_id"],
                today - timedelta(days=i),
                sc["classes"]["P3"],
                sc[who]["user_id"],
                status,
                sc["teacher"]["user_id"],
            )
    finally:
        await conn.close()


async def test_comment_drafts_then_at_risk(
    client: httpx.AsyncClient,
    container: Container,
    mailbox: Mailbox,
    owner_dsn: str,
    tutor_model: FakeTutorModel,
) -> None:
    sc = await _gradebook_school(client, container, mailbox, "insights")
    teacher, principal, vice, maths = sc["teacher"], sc["principal"], sc["vice"], sc["maths"]
    term, p3 = sc["term_id"], sc["classes"]["P3"]
    ada, bola = sc["s1"]["user_id"], sc["s2"]["user_id"]
    await _approved(client, sc, "MTH", enter=maths, approve=principal, marks=FAILING)
    await _approved(
        client,
        sc,
        "ENG",
        enter=principal,
        approve=vice,
        marks={"s1": (5, 10, 10, 40), "s2": (3, 4, 4, 20)},  # Ada 65, Bola 31
    )
    body = {"term_id": term, "class_id": p3}

    off = await client.post(f"{INS}/comment-drafts", headers=bearer(teacher), json=body)
    assert off.json()["code"] == "feature_disabled"
    await _flags(owner_dsn, ai__report_comments=True, insights__at_risk=True)

    # Only the class teacher drafts the teacher's comment; a head drafts the head's.
    not_theirs = await client.post(f"{INS}/comment-drafts", headers=bearer(maths), json=body)
    assert not_theirs.status_code == 403
    drafted = await client.post(f"{INS}/comment-drafts", headers=bearer(teacher), json=body)
    assert drafted.status_code == 200, drafted.text
    d = drafted.json()
    assert d["which"] == "teacher"
    assert {x["student_id"] for x in d["drafts"]} == {ada, bola}
    assert all(x["draft"].startswith("Draft comment for s") for x in d["drafts"])
    assert all(x["current"] is None for x in d["drafts"])
    call = tutor_model.calls[-1]
    # First names and figures only: no surnames or ids reach the model.
    assert "Ada" in call["prompt"]
    assert "Obi" not in call["prompt"]
    assert ada not in call["prompt"]
    assert "class teacher" in call["system"]
    head = await client.post(
        f"{INS}/comment-drafts",
        headers=bearer(principal),
        json={**body, "which": "head", "student_ids": [bola]},
    )
    assert head.status_code == 200, head.text
    assert [x["student_id"] for x in head.json()["drafts"]] == [bola]
    teacher_as_head = await client.post(
        f"{INS}/comment-drafts", headers=bearer(teacher), json={**body, "which": "head"}
    )
    assert teacher_as_head.status_code == 403

    # When the model is down, say so; nothing is half-saved.
    tutor_model.fail = True
    down = await client.post(f"{INS}/comment-drafts", headers=bearer(teacher), json=body)
    assert down.status_code == 502
    tutor_model.fail = False

    # Before release, the marks entered so far already show who is struggling.
    early = (await client.get(f"{INS}/at-risk", headers=bearer(teacher))).json()
    [struggling] = early["students"]
    assert (struggling["student_id"], struggling["level"]) == (bola, "medium")
    assert [f["area"] for f in struggling["flags"]] == ["this_term"]
    reason = struggling["flags"][0]["reason"]
    assert reason.startswith("Below the pass mark so far this term in ")
    assert "English" in reason
    assert "Mathematics" in reason

    released = await client.post(
        f"{AS}/terms/{term}/classes/{p3}/release", headers=bearer(principal)
    )
    assert released.status_code == 200, released.text
    late = await client.post(f"{INS}/comment-drafts", headers=bearer(teacher), json=body)
    assert late.json()["code"] == "results_released"

    # Students who need attention: Bola failed both subjects and missed school.
    await _attendance(owner_dsn, sc, "s1", ["present"] * 12)
    await _attendance(owner_dsn, sc, "s2", ["present"] * 4 + ["absent"] * 8)
    report = await client.get(f"{INS}/at-risk", headers=bearer(teacher))
    assert report.status_code == 200, report.text
    r = report.json()
    assert (r["students_checked"], r["high"], r["medium"]) == (2, 1, 0)
    [student] = r["students"]
    assert (student["student_id"], student["level"], student["class_name"]) == (
        bola,
        "high",
        "P3",
    )
    reasons = [f["reason"] for f in student["flags"]]
    assert reasons[0] == "Attended 33% of school days this term (8 absent of 12)"
    assert "Absent 8 days in the last two weeks" in reasons
    assert any(x.startswith("Average of 29.5") for x in reasons)
    assert any(x.startswith("Failed 2 subjects") for x in reasons)

    # The school's own thresholds apply: with the absence-run alert off, that flag goes.
    off = await client.patch(
        "/api/v1/attendance/register-settings",
        headers=bearer(sc["director"]),
        json={"alert_after_absences": 0},
    )
    assert off.status_code == 200, off.text
    again = (await client.get(f"{INS}/at-risk", headers=bearer(teacher))).json()
    assert not any(f["reason"].startswith("Absent ") for f in again["students"][0]["flags"])

    # Leaders see their part of the school; others see nothing.
    whole = await client.get(f"{INS}/at-risk?level=high", headers=bearer(principal))
    assert [s["student_id"] for s in whole.json()["students"]] == [bola]
    one = await client.get(f"{INS}/at-risk?class_id={p3}&level=medium", headers=bearer(principal))
    assert one.json()["students"] == []
    assert (await client.get(f"{INS}/at-risk", headers=bearer(maths))).status_code == 403
    assert (
        await client.get(f"{INS}/at-risk?class_id={p3}", headers=bearer(maths))
    ).status_code == 403
    assert (await client.get(f"{INS}/at-risk", headers=bearer(sc["s1"]))).status_code == 403

    trail = await client.get("/api/v1/audit-events?limit=100", headers=bearer(sc["director"]))
    made = [e for e in trail.json()["items"] if e["action"] == "insights.comment_drafts_made"]
    assert len(made) == 2
