"""Timetables, the school calendar, lesson notes and end-of-session promotion, end to end."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import asyncpg
import httpx
import pytest

from app.infrastructure.container import Container
from tests.integration.conftest import Mailbox
from tests.integration.helpers import bearer
from tests.integration.test_clinic_and_gate import _notices
from tests.integration.test_finance_flows import _today
from tests.integration.test_gradebook import AS, _gradebook_school
from tests.integration.test_payment_proofs_flows import _parent
from tests.integration.test_results import _approved

pytestmark = pytest.mark.integration

ACA = "/api/v1/academics"
TT = "/api/v1/timetables"
CAL = "/api/v1/calendar"
LN = "/api/v1/lesson-notes"
PRO = "/api/v1/promotions"


async def _class(
    client: httpx.AsyncClient,
    sc: dict[str, Any],
    code: str,
    *,
    level: str = "p3",
    capacity: int | None = None,
) -> str:
    r = await client.post(
        f"{ACA}/classes",
        headers=bearer(sc["director"]),
        json={"name": code, "code": code, "grade_level": level, "capacity": capacity},
    )
    assert r.status_code == 201, r.text
    class_id: str = r.json()["id"]
    return class_id


async def test_timetable_clashes_and_who_reads_it(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox, owner_dsn: str
) -> None:
    sc = await _gradebook_school(client, container, mailbox, "timetable")
    parent = await _parent(client, container, mailbox, sc, "timetable")
    principal, maths, teacher = sc["principal"], sc["maths"], sc["teacher"]
    p3, mth, eng = sc["classes"]["P3"], sc["subjects"]["MTH"], sc["subjects"]["ENG"]
    week = [
        {"day": 1, "start": "08:00", "end": "08:40", "subject_id": mth},
        {
            "day": 1,
            "start": "08:40",
            "end": "09:20",
            "subject_id": eng,
            "teacher_id": teacher["user_id"],
            "room": "Room 4",
        },
        {"day": 1, "start": "10:00", "end": "10:20", "label": "Break"},
    ]

    # Only leaders set timetables, and periods of a class can't overlap.
    refused = await client.put(
        f"{TT}/classes/{p3}", headers=bearer(teacher), json={"periods": week}
    )
    assert refused.status_code == 403
    overlap = [*week, {"day": 1, "start": "09:00", "end": "09:30", "label": "Assembly"}]
    clash = await client.put(
        f"{TT}/classes/{p3}", headers=bearer(principal), json={"periods": overlap}
    )
    assert (clash.status_code, clash.json()["code"]) == (409, "periods_overlap"), clash.text
    bad_time = [{"day": 1, "start": "8:00", "end": "08:40", "label": "Assembly"}]
    assert (
        await client.put(
            f"{TT}/classes/{p3}", headers=bearer(principal), json={"periods": bad_time}
        )
    ).status_code == 422
    saved = await client.put(
        f"{TT}/classes/{p3}", headers=bearer(principal), json={"periods": week}
    )
    assert saved.status_code == 200, saved.text
    periods = saved.json()["periods"]
    assert [(p["start"], p["subject_name"], p["teacher_name"]) for p in periods] == [
        ("08:00", "Mathematics", "Sola Subject"),  # defaults to the subject's teacher
        ("08:40", "English", "Tunde Teacher"),
        ("10:00", None, None),
    ]
    assert periods[0]["day_name"] == "Monday"

    # The maths teacher can't be in P3B while teaching P3.
    p4 = await _class(client, sc, "P3B")
    link = await client.put(
        f"{ACA}/classes/{p4}/subjects/{mth}",
        headers=bearer(sc["director"]),
        json={"teacher_id": maths["user_id"]},
    )
    assert link.status_code == 200, link.text
    other = [{"day": 1, "start": "08:20", "end": "09:00", "subject_id": mth}]
    busy = await client.put(
        f"{TT}/classes/{p4}", headers=bearer(principal), json={"periods": other}
    )
    assert (busy.status_code, busy.json()["code"]) == (409, "teacher_clash"), busy.text
    assert "Sola Subject already teaches P3 on Monday at 08:20" in busy.json()["title"]
    later = [{"day": 1, "start": "08:40", "end": "09:20", "subject_id": mth}]
    assert (
        await client.put(f"{TT}/classes/{p4}", headers=bearer(principal), json={"periods": later})
    ).status_code == 200

    # The database refuses a double booking even if the application check is bypassed.
    conn = await asyncpg.connect(owner_dsn)
    try:
        async with conn.transaction():
            await conn.execute("SET LOCAL app.rls_bypass = 'on'")
            row = await conn.fetchrow(
                "SELECT tenant_id, term_id FROM timetable_periods WHERE class_id = $1 LIMIT 1", p4
            )
            assert row is not None
            with pytest.raises(asyncpg.ExclusionViolationError):
                await conn.execute(
                    """
                    INSERT INTO timetable_periods
                      (tenant_id, id, term_id, class_id, day, start_minute, end_minute,
                       subject_id, teacher_id)
                    VALUES ($1, gen_random_uuid(), $2, $3, 1, 490, 520, $4, $5)
                    """,
                    row["tenant_id"],
                    row["term_id"],
                    p3,
                    mth,
                    maths["user_id"],
                )
    finally:
        await conn.close()

    # Who reads it: the class's students and parents, staff in the section, each teacher's week.
    mine = await client.get(f"{TT}/me", headers=bearer(maths))
    assert [(p["class_name"], p["start"]) for p in mine.json()["periods"]] == [
        ("P3", "08:00"),
        ("P3B", "08:40"),
    ]
    ada = await client.get(f"{TT}/me", headers=bearer(sc["s1"]))
    assert ada.json()["class_name"] == "P3"
    assert len(ada.json()["periods"]) == 3
    child = await client.get(f"{TT}/me", headers=bearer(parent))
    assert child.json()["class_id"] == p3, child.text
    assert (await client.get(f"{TT}/classes/{p3}", headers=bearer(sc["s1"]))).status_code == 200
    assert (await client.get(f"{TT}/classes/{p3}", headers=bearer(sc["s3"]))).status_code == 404
    assert (await client.get(f"{TT}/classes/{p3}", headers=bearer(sc["bursar"]))).status_code == 403
    assert (await client.get(f"{TT}/classes/{p4}", headers=bearer(teacher))).status_code == 200

    # Clearing a week is allowed and audited.
    assert (
        await client.put(f"{TT}/classes/{p4}", headers=bearer(principal), json={"periods": []})
    ).json()["periods"] == []
    log = await client.get(
        "/api/v1/audit-events",
        headers=bearer(sc["director"]),
        params={"action": "planning.timetable_set"},
    )
    assert len(log.json()["items"]) == 3


async def test_school_calendar(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox
) -> None:
    sc = await _gradebook_school(client, container, mailbox, "calendar")
    d = sc["director"]
    today = _today()
    holiday = {
        "title": "Independence Day",
        "category": "holiday",
        "starts_on": str(today + timedelta(days=3)),
    }
    sports = {
        "title": "Primary sports day",
        "category": "event",
        "starts_on": str(today + timedelta(days=5)),
        "start_time": "09:00",
        "end_time": "13:00",
        "levels": ["p3"],
    }
    seniors = {
        "title": "JSS mock exams",
        "category": "exam",
        "starts_on": str(today + timedelta(days=10)),
        "ends_on": str(today + timedelta(days=14)),
        "levels": ["jss1"],
    }
    ids = {}
    for key, body in (("holiday", holiday), ("sports", sports), ("seniors", seniors)):
        r = await client.post(f"{CAL}/events", headers=bearer(d), json=body)
        assert r.status_code == 201, r.text
        ids[key] = r.json()["id"]
    assert (
        await client.post(f"{CAL}/events", headers=bearer(sc["teacher"]), json=holiday)
    ).status_code == 403
    half = {**sports, "end_time": None}
    assert (await client.post(f"{CAL}/events", headers=bearer(d), json=half)).status_code == 422
    backwards = {**seniors, "ends_on": str(today)}
    assert (
        await client.post(f"{CAL}/events", headers=bearer(d), json=backwards)
    ).status_code == 422

    span = {"from": str(today - timedelta(days=40)), "to": str(today + timedelta(days=60))}
    ada = await client.get(CAL, headers=bearer(sc["s1"]), params=span)
    assert ada.status_code == 200, ada.text
    assert [e["title"] for e in ada.json()["events"]] == ["Independence Day", "Primary sports day"]
    assert ada.json()["events"][0]["all_day"] is True
    assert ada.json()["events"][1]["start_time"] == "09:00"
    assert [t["id"] for t in ada.json()["terms"]] == [sc["term_id"]]
    chidi = await client.get(CAL, headers=bearer(sc["s3"]), params=span)
    assert [e["title"] for e in chidi.json()["events"]] == ["Independence Day", "JSS mock exams"]
    everyone = await client.get(CAL, headers=bearer(d), params=span)
    assert len(everyone.json()["events"]) == 3
    senior = await client.get(CAL, headers=bearer(d), params={**span, "level": "jss1"})
    assert [e["title"] for e in senior.json()["events"]] == ["Independence Day", "JSS mock exams"]
    too_long = {"from": str(today), "to": str(today + timedelta(days=500))}
    assert (await client.get(CAL, headers=bearer(d), params=too_long)).status_code == 422

    moved = await client.put(
        f"{CAL}/events/{ids['sports']}",
        headers=bearer(d),
        json={**sports, "title": "Inter-house sports", "starts_on": str(today + timedelta(days=6))},
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["title"] == "Inter-house sports"
    gone = await client.post(f"{CAL}/events/{ids['seniors']}/cancel", headers=bearer(d))
    assert gone.json()["cancelled"] is True
    assert (
        await client.put(f"{CAL}/events/{ids['seniors']}", headers=bearer(d), json=seniors)
    ).json()["code"] == "event_cancelled"
    chidi = await client.get(CAL, headers=bearer(sc["s3"]), params=span)
    assert [e["title"] for e in chidi.json()["events"]] == ["Independence Day"]
    log = await client.get(
        "/api/v1/audit-events", headers=bearer(d), params={"action": "planning."}
    )
    assert {e["action"] for e in log.json()["items"]} == {
        "planning.event_created",
        "planning.event_updated",
        "planning.event_cancelled",
    }
    update = next(e for e in log.json()["items"] if e["action"] == "planning.event_updated")
    assert set(update["details"]["changes"]) == {"title", "starts_on", "ends_on"}


async def test_lesson_notes_review(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox
) -> None:
    sc = await _gradebook_school(client, container, mailbox, "notes")
    parent = await _parent(client, container, mailbox, sc, "notes")
    maths, principal, teacher = sc["maths"], sc["principal"], sc["teacher"]
    p3, mth, eng = sc["classes"]["P3"], sc["subjects"]["MTH"], sc["subjects"]["ENG"]
    body = {
        "class_id": p3,
        "subject_id": mth,
        "week": 1,
        "topic": "Fractions",
        "objectives": "Name halves and quarters.",
        "content": "Fold paper into halves, then quarters.",
    }
    made = await client.post(LN, headers=bearer(maths), json=body)
    assert made.status_code == 201, made.text
    note = made.json()["id"]
    assert made.json()["status"] == "draft"
    again = await client.post(LN, headers=bearer(maths), json=body)
    assert (again.status_code, again.json()["code"]) == (409, "note_exists")
    other = await client.post(LN, headers=bearer(maths), json={**body, "subject_id": eng})
    assert (other.status_code, other.json()["code"]) == (403, "not_your_subject")
    assert (await client.post(LN, headers=bearer(sc["s1"]), json=body)).status_code == 403

    # A draft is the author's alone.
    assert (await client.get(LN, headers=bearer(teacher))).json() == []
    assert (await client.get(f"{LN}/{note}", headers=bearer(principal))).status_code == 404
    assert len((await client.get(LN, headers=bearer(maths), params={"mine": True})).json()) == 1

    assert (await client.post(f"{LN}/{note}/submit", headers=bearer(maths))).json()["status"] == (
        "submitted"
    )
    locked = await client.put(
        f"{LN}/{note}", headers=bearer(maths), json={"topic": "x", "content": "y"}
    )
    assert locked.json()["code"] == "note_locked"
    bare = await client.post(
        f"{LN}/{note}/review", headers=bearer(principal), json={"approve": False}
    )
    assert bare.status_code == 422
    back = await client.post(
        f"{LN}/{note}/review",
        headers=bearer(principal),
        json={"approve": False, "comment": "Add a practical activity."},
    )
    assert back.json()["status"] == "returned", back.text
    assert (
        await client.post(f"{LN}/{note}/review", headers=bearer(teacher), json={"approve": True})
    ).status_code == 403
    notices = await _notices(client, maths)
    assert notices[0]["title"] == "Lesson note returned: Mathematics week 1, P3"
    assert notices[0]["body"] == "Add a practical activity."

    fixed = await client.put(
        f"{LN}/{note}",
        headers=bearer(maths),
        json={"topic": "Fractions", "content": "Fold paper; share a pizza in quarters."},
    )
    assert fixed.status_code == 200, fixed.text
    await client.post(f"{LN}/{note}/submit", headers=bearer(maths))
    ok = await client.post(f"{LN}/{note}/review", headers=bearer(principal), json={"approve": True})
    assert ok.json()["status"] == "approved", ok.text

    # Families read approved notes of their class, without the staff-room review.
    ada = await client.get(LN, headers=bearer(sc["s1"]))
    assert [(n["topic"], n["review_comment"]) for n in ada.json()] == [("Fractions", None)]
    assert len((await client.get(LN, headers=bearer(parent))).json()) == 1
    assert (await client.get(f"{LN}/{note}", headers=bearer(sc["s3"]))).status_code == 404
    staff = await client.get(f"{LN}/{note}", headers=bearer(teacher))
    assert staff.status_code == 200, staff.text
    assert staff.json()["review_comment"] is None
    assert staff.json()["reviewed_by"]
    log = await client.get(
        "/api/v1/audit-events", headers=bearer(sc["director"]), params={"action": "planning."}
    )
    assert [e["action"] for e in log.json()["items"]].count("planning.lesson_note_submitted") == 2


async def test_end_of_session_promotion(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox, owner_dsn: str
) -> None:
    sc = await _gradebook_school(client, container, mailbox, "promote")
    d, principal, vice, maths = sc["director"], sc["principal"], sc["vice"], sc["maths"]
    p3, term = sc["classes"]["P3"], sc["term_id"]
    ada, bola = sc["s1"]["user_id"], sc["s2"]["user_id"]
    await _approved(client, sc, "MTH", enter=maths, approve=principal)
    await _approved(client, sc, "ENG", enter=principal, approve=vice)
    released = await client.post(
        f"{AS}/terms/{term}/classes/{p3}/release", headers=bearer(principal)
    )
    assert released.status_code == 200, released.text

    today = _today()
    nxt = await client.post(
        f"{ACA}/sessions",
        headers=bearer(d),
        json={
            "name": "Next session",
            "starts_on": str(today + timedelta(days=210)),
            "ends_on": str(today + timedelta(days=560)),
        },
    )
    assert nxt.status_code == 201, nxt.text
    now_s, next_s = sc["session_id"], nxt.json()["id"]
    p4 = await _class(client, sc, "P4", level="p4", capacity=1)
    # Ada follows the Arts combination; P4 offers Literature, so she takes it there next session.
    lit = await client.post(
        f"{ACA}/subjects",
        headers=bearer(d),
        json={"name": "Literature", "code": "LIT", "grade_level": "p4", "elective": True},
    )
    assert lit.status_code == 201, lit.text
    linked = await client.put(
        f"{ACA}/classes/{p4}/subjects/{lit.json()['id']}", headers=bearer(d), json={}
    )
    assert linked.status_code == 200, linked.text
    arts = await client.post(
        f"{ACA}/combinations", headers=bearer(d), json={"name": "Arts", "subject_codes": ["LIT"]}
    )
    assert arts.status_code == 201, arts.text
    chose = await client.put(
        f"{ACA}/classes/{p3}/subject-choices",
        headers=bearer(d),
        json={"student_ids": [ada], "combination_id": arts.json()["id"]},
    )
    assert chose.status_code == 200, chose.text

    sheet = await client.get(
        f"{PRO}/classes/{p3}",
        headers=bearer(principal),
        params={"session_id": now_s, "pass_mark": "74.75"},
    )
    assert sheet.status_code == 200, sheet.text
    rows = {s["name"]: s for s in sheet.json()["students"]}
    assert (rows["Ada Obi"]["average"], rows["Ada Obi"]["suggested"]) == ("74.50", "repeat")
    assert (rows["Bola Ade"]["average"], rows["Bola Ade"]["suggested"]) == ("75.00", "promote")
    assert rows["Ada Obi"]["terms_counted"] == 1
    body = sheet.json()
    assert (body["grade_level"], body["next_level"], body["next_level_name"]) == (
        "p3",
        "p4",
        "Primary 4",
    )
    assert body["next_classes"] == [{"id": p4, "name": "P4"}]
    assert (
        await client.get(
            f"{PRO}/classes/{p3}", headers=bearer(sc["teacher"]), params={"session_id": now_s}
        )
    ).status_code == 403

    url = f"{PRO}/classes/{p3}"
    base = {"from_session_id": now_s, "to_session_id": next_s}
    wrong = {
        **base,
        "decisions": [{"student_id": ada, "outcome": "repeat", "to_class_id": p4}],
    }
    refused = await client.post(url, headers=bearer(principal), json=wrong)
    assert (refused.status_code, refused.json()["code"]) == (422, "not_the_same_level")
    sideways = {
        **base,
        "decisions": [{"student_id": bola, "outcome": "promote", "to_class_id": p3}],
    }
    refused = await client.post(url, headers=bearer(principal), json=sideways)
    assert (refused.status_code, refused.json()["code"]) == (422, "not_a_later_level")
    stranger = {**base, "decisions": [{"student_id": sc["s3"]["user_id"], "outcome": "leave"}]}
    assert (await client.post(url, headers=bearer(principal), json=stranger)).status_code == 422
    first = await client.post(
        url,
        headers=bearer(principal),
        json={
            **base,
            "decisions": [
                {"student_id": bola, "outcome": "promote", "to_class_id": p4},
                {"student_id": ada, "outcome": "repeat", "to_class_id": p3, "note": "Retake maths"},
            ],
        },
    )
    assert first.status_code == 200, first.text
    assert all(p["enrolment_id"] for p in first.json())

    # P4 holds one: Ada can't follow while Bola is there; nothing changes when refused.
    full = await client.post(
        url,
        headers=bearer(principal),
        json={**base, "decisions": [{"student_id": ada, "outcome": "promote", "to_class_id": p4}]},
    )
    assert (full.status_code, full.json()["code"]) == (409, "class_full"), full.text
    # Bola leaves instead; that frees the place and Ada is promoted after all.
    moved = await client.post(
        url,
        headers=bearer(principal),
        json={
            **base,
            "decisions": [
                {"student_id": bola, "outcome": "leave"},
                {"student_id": ada, "outcome": "promote", "to_class_id": p4},
            ],
        },
    )
    assert moved.status_code == 200, moved.text
    conn = await asyncpg.connect(owner_dsn)
    try:
        async with conn.transaction():
            await conn.execute("SET LOCAL app.rls_bypass = 'on'")
            rows_db = await conn.fetch(
                """
                SELECT student_id::text AS who, class_id::text AS cls, status
                FROM academic_enrolments WHERE session_id = $1 ORDER BY enrolled_at
                """,
                next_s,
            )
    finally:
        await conn.close()
    active = {(r["who"], r["cls"]) for r in rows_db if r["status"] == "active"}
    assert active == {(ada, p4)}
    conn = await asyncpg.connect(owner_dsn)
    try:
        async with conn.transaction():
            await conn.execute("SET LOCAL app.rls_bypass = 'on'")
            carried = await conn.fetch(
                "SELECT subject_id::text AS s FROM academic_subject_choices "
                "WHERE session_id = $1 AND student_id = $2",
                next_s,
                ada,
            )
            combo = await conn.fetchval(
                "SELECT combination_id::text FROM academic_student_combinations "
                "WHERE session_id = $1 AND student_id = $2",
                next_s,
                ada,
            )
    finally:
        await conn.close()
    assert [r["s"] for r in carried] == [lit.json()["id"]]
    assert combo == arts.json()["id"]
    assert {r["status"] for r in rows_db if r["who"] == bola} == {"withdrawn"}

    again = await client.get(
        f"{PRO}/classes/{p3}", headers=bearer(principal), params={"session_id": now_s}
    )
    decided = {s["name"]: s["decision"]["outcome"] for s in again.json()["students"]}
    assert decided == {"Ada Obi": "promote", "Bola Ade": "leave"}
    log = await client.get(
        "/api/v1/audit-events",
        headers=bearer(d),
        params={"action": "academics.promotion_decided"},
    )
    assert len(log.json()["items"]) == 4
