"""Computer-based tests end to end: the bank, a leader-opened test, a self-opened practice quiz,
sitting, the clock, results and the database guards."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import asyncpg
import httpx
import pytest

from app.infrastructure.container import Container
from tests.integration.conftest import Mailbox
from tests.integration.helpers import bearer
from tests.integration.test_gradebook import _gradebook_school
from tests.integration.test_payment_proofs_flows import _parent

pytestmark = pytest.mark.integration

CBT = "/api/v1/cbt"
SEC = "/api/v1/academics/sections"


def _iso(delta: timedelta) -> str:
    return (datetime.now(UTC) + delta).isoformat()


QUESTIONS: list[dict[str, Any]] = [
    {
        "kind": "single_choice",
        "prompt": "What is 7 x 8?",
        "options": ["54", "56", "64", "48"],
        "correct": [1],
        "explanation": "7 eights are 56.",
        "topic": "Times tables",
    },
    {
        "kind": "multiple_choice",
        "prompt": "Which are even?",
        "options": ["2", "3", "4", "9"],
        "correct": [0, 2],
        "points": "2",
    },
    {"kind": "true_false", "prompt": "Zero is an even number.", "correct": [0]},
    {"kind": "numeric", "prompt": "Half of 9?", "value": "4.5", "tolerance": "0"},
    {"kind": "short_text", "prompt": "Name a shape with three sides.", "accepted": ["Triangle"]},
]


async def _questions(client: httpx.AsyncClient, who: dict[str, Any], subject: str) -> list[str]:
    ids = []
    for body in QUESTIONS:
        r = await client.post(
            f"{CBT}/questions", headers=bearer(who), json={**body, "subject_id": subject}
        )
        assert r.status_code == 201, r.text
        ids.append(r.json()["id"])
    return ids


def _right(paper: dict[str, Any]) -> list[dict[str, Any]]:
    """Ada's answers: everything right except the short-text one."""
    by_prompt = {q["prompt"]: q for q in paper["questions"]}

    def option(prompt: str, *texts: str) -> list[str]:
        return [o["id"] for o in by_prompt[prompt]["options"] if o["text"] in texts]

    return [
        {
            "item_id": by_prompt["What is 7 x 8?"]["item_id"],
            "answer": option("What is 7 x 8?", "56"),
        },
        {
            "item_id": by_prompt["Which are even?"]["item_id"],
            "answer": option("Which are even?", "2", "4"),
        },
        {
            "item_id": by_prompt["Zero is an even number."]["item_id"],
            "answer": option("Zero is an even number.", "True"),
        },
        {"item_id": by_prompt["Half of 9?"]["item_id"], "answer": "4.50"},
        {"item_id": by_prompt["Name a shape with three sides."]["item_id"], "answer": "square"},
    ]


async def test_bank_test_and_results(
    client: httpx.AsyncClient,
    container: Container,
    mailbox: Mailbox,
    owner_dsn: str,
    app_dsn: str,
    console_dsn: str,
) -> None:
    sc = await _gradebook_school(client, container, mailbox, "cbt")
    parent = await _parent(client, container, mailbox, sc, "cbt")
    maths, principal, bursar = sc["maths"], sc["principal"], sc["bursar"]
    ada, bola = sc["s1"], sc["s2"]
    mth, eng, p3 = sc["subjects"]["MTH"], sc["subjects"]["ENG"], sc["classes"]["P3"]

    # The bank: the maths teacher writes maths questions, not English ones; the bursar writes none.
    qids = await _questions(client, maths, mth)
    one = {**QUESTIONS[0], "subject_id": eng}
    refused = await client.post(f"{CBT}/questions", headers=bearer(maths), json=one)
    assert (refused.status_code, refused.json().get("code")) == (403, "not_your_subject"), (
        refused.text
    )
    assert (
        await client.post(f"{CBT}/questions", headers=bearer(bursar), json=one)
    ).status_code == 403
    bad = {**QUESTIONS[0], "subject_id": mth, "correct": [0, 1]}
    assert (
        await client.post(f"{CBT}/questions", headers=bearer(maths), json=bad)
    ).status_code == 422
    listed = await client.get(f"{CBT}/questions", headers=bearer(maths), params={"q": "7 x 8"})
    assert [q["prompt"] for q in listed.json()["items"]] == ["What is 7 x 8?"]

    # A test: the teacher drafts it, a leader opens it.
    exam_body = {
        "subject_id": mth,
        "kind": "test",
        "title": "Week 9 maths test",
        "class_ids": [p3],
        "duration_minutes": 30,
        "opens_at": _iso(-timedelta(minutes=1)),
        "closes_at": _iso(timedelta(hours=1)),
        "results_policy": "on_release",
    }
    made = await client.post(f"{CBT}/exams", headers=bearer(maths), json=exam_body)
    assert made.status_code == 201, made.text
    exam = made.json()["id"]
    paper_set = await client.put(
        f"{CBT}/exams/{exam}/questions",
        headers=bearer(maths),
        json={"items": [{"question_id": q} for q in qids]},
    )
    assert paper_set.status_code == 200, paper_set.text
    assert (paper_set.json()["question_count"], paper_set.json()["total_points"]) == (5, "6.00")
    self_open = await client.post(f"{CBT}/exams/{exam}/publish", headers=bearer(maths))
    assert (self_open.status_code, self_open.json()["code"]) == (403, "leader_publishes")
    opened = await client.post(f"{CBT}/exams/{exam}/publish", headers=bearer(principal))
    assert opened.status_code == 200, opened.text
    assert all(i["frozen"] for i in opened.json()["items"])
    # Changing the bank afterwards doesn't change the paper.
    edit = {**QUESTIONS[0], "prompt": "What is 8 x 7?"}
    assert (
        await client.put(f"{CBT}/questions/{qids[0]}", headers=bearer(maths), json=edit)
    ).status_code == 200
    frozen = (await client.get(f"{CBT}/exams/{exam}", headers=bearer(maths))).json()
    assert frozen["items"][0]["prompt"] == "What is 7 x 8?"
    assert (
        await client.put(f"{CBT}/exams/{exam}/questions", headers=bearer(maths), json={"items": []})
    ).json()["code"] == "exam_not_draft"

    # Students see it; staff can't sit it.
    mine = (await client.get(f"{CBT}/my-exams", headers=bearer(ada))).json()
    assert [(e["title"], e["state"], e["can_start"]) for e in mine] == [
        ("Week 9 maths test", "open", True)
    ]
    assert (
        await client.post(f"{CBT}/exams/{exam}/attempts", headers=bearer(bursar))
    ).status_code == 403

    # Ada sits it. The paper never carries the answers.
    started = await client.post(f"{CBT}/exams/{exam}/attempts", headers=bearer(ada))
    assert started.status_code == 200, started.text
    paper = started.json()
    assert len(paper["questions"]) == 5
    assert 1700 < paper["seconds_left"] <= 1800
    assert "explanation" not in started.text
    assert "right_answer" not in started.text
    again = await client.post(f"{CBT}/exams/{exam}/attempts", headers=bearer(ada))
    assert again.json()["attempt_id"] == paper["attempt_id"]
    attempt = paper["attempt_id"]
    wrong = [{"item_id": paper["questions"][0]["item_id"], "answer": ["z"]}]
    bad_answer = await client.put(
        f"{CBT}/attempts/{attempt}/answers", headers=bearer(ada), json={"answers": wrong}
    )
    assert (bad_answer.status_code, bad_answer.json()["code"]) == (422, "invalid_answer")
    saved = await client.put(
        f"{CBT}/attempts/{attempt}/answers", headers=bearer(ada), json={"answers": _right(paper)}
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["answered"] == 5
    # Someone else's attempt is invisible.
    assert (
        await client.put(
            f"{CBT}/attempts/{attempt}/answers",
            headers=bearer(bola),
            json={"answers": _right(paper)},
        )
    ).status_code == 404
    resumed = (await client.get(f"{CBT}/attempts/{attempt}/paper", headers=bearer(ada))).json()
    assert sum(1 for q in resumed["questions"] if q["answer"]) == 5
    done = await client.post(f"{CBT}/attempts/{attempt}/submit", headers=bearer(ada))
    assert done.status_code == 200, done.text
    assert (done.json()["status"], done.json()["results_visible"], done.json()["score"]) == (
        "submitted",
        False,
        None,
    )
    twice = await client.post(f"{CBT}/attempts/{attempt}/submit", headers=bearer(ada))
    assert twice.json()["status"] == "submitted"
    no_more = await client.post(f"{CBT}/exams/{exam}/attempts", headers=bearer(ada))
    assert (no_more.status_code, no_more.json()["code"]) == (409, "no_attempts_left")

    # Bola starts and walks away; the worker submits it when the time is up.
    bolas = (await client.post(f"{CBT}/exams/{exam}/attempts", headers=bearer(bola))).json()
    conn = await asyncpg.connect(owner_dsn)
    try:
        await conn.execute("SET app.rls_bypass = 'on'")
        await conn.execute(
            "UPDATE cbt_attempts SET deadline_at = now() - interval '5 minutes' WHERE id = $1",
            bolas["attempt_id"],
        )
    finally:
        await conn.close()
    assert await container.use_cases.cbt_taking.finish_overdue() >= 1

    # The teacher's results, with the item analysis.
    results = await client.get(f"{CBT}/exams/{exam}/results", headers=bearer(maths))
    assert results.status_code == 200, results.text
    body = results.json()
    assert (body["sat"], body["expected"]) == (2, 2)
    rows = {r["full_name"]: r for r in body["students"]}
    assert (rows["Ada Obi"]["score"], rows["Ada Obi"]["percent"]) == ("5.00", "83.33")
    assert (rows["Bola Ade"]["score"], rows["Bola Ade"]["auto_submitted"]) == ("0.00", True)
    assert body["highest_percent"] == "83.33"
    assert sorted(i["percent_correct"] for i in body["items"]) == ["0.00"] + ["50.00"] * 4
    assert (
        await client.get(f"{CBT}/exams/{exam}/results", headers=bearer(bursar))
    ).status_code == 403

    # Families see the score only once results are released.
    before = (
        await client.get(
            f"{CBT}/my-exams", headers=bearer(parent), params={"student_id": ada["user_id"]}
        )
    ).json()
    assert (before[0]["results_visible"], before[0]["score"]) == (False, None)
    assert (
        await client.get(
            f"{CBT}/my-exams", headers=bearer(parent), params={"student_id": bola["user_id"]}
        )
    ).status_code == 403
    released = await client.post(f"{CBT}/exams/{exam}/release", headers=bearer(maths))
    assert released.status_code == 200, released.text
    after = (
        await client.get(
            f"{CBT}/my-exams", headers=bearer(parent), params={"student_id": ada["user_id"]}
        )
    ).json()
    assert (after[0]["results_visible"], after[0]["percent"]) == (True, "83.33")
    review = (await client.get(f"{CBT}/attempts/{attempt}", headers=bearer(parent))).json()
    first = next(q for q in review["questions"] if q["prompt"] == "What is 7 x 8?")
    assert (first["explanation"], first["marks"]) == ("7 eights are 56.", "1.00")
    shape = next(q for q in review["questions"] if q["kind"] == "short_text")
    assert (shape["your_answer"], shape["right_answer"], shape["marks"]) == (
        "square",
        ["Triangle"],
        "0.00",
    )
    notices = await client.get("/api/v1/notifications", headers=bearer(parent))
    assert any("Results are out" in n["title"] for n in notices.json()["items"]), notices.text

    # The database itself refuses to change a submitted mark or a published paper.
    conn = await asyncpg.connect(console_dsn)
    try:
        await conn.execute("SET app.rls_bypass = 'on'")
        with pytest.raises(asyncpg.CheckViolationError):
            await conn.execute("UPDATE cbt_attempts SET score = 6 WHERE id = $1", attempt)
        with pytest.raises(asyncpg.CheckViolationError):
            await conn.execute("UPDATE cbt_exam_items SET points = 50 WHERE exam_id = $1", exam)
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await conn.execute("DELETE FROM cbt_questions WHERE id = $1", qids[1])
    finally:
        await conn.close()

    # Every step is in the audit trail.
    trail = await client.get(
        "/api/v1/audit-events",
        headers=bearer(sc["director"]),
        params={"action": "cbt.exam_published"},
    )
    assert len(trail.json()["items"]) == 1


async def test_practice_quiz_and_section_switch(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox
) -> None:
    sc = await _gradebook_school(client, container, mailbox, "quiz")
    maths, ada, d = sc["maths"], sc["s1"], sc["director"]
    mth, p3 = sc["subjects"]["MTH"], sc["classes"]["P3"]
    qids = await _questions(client, maths, mth)
    quiz = await client.post(
        f"{CBT}/exams",
        headers=bearer(maths),
        json={
            "subject_id": mth,
            "kind": "practice",
            "title": "Times tables practice",
            "class_ids": [p3],
            "duration_minutes": 10,
            "opens_at": _iso(-timedelta(minutes=1)),
            "closes_at": _iso(timedelta(days=7)),
            "max_attempts": 3,
            "shuffle_questions": False,
            "results_policy": "after_submit",
        },
    )
    assert quiz.status_code == 201, quiz.text
    qz = quiz.json()["id"]
    await client.put(
        f"{CBT}/exams/{qz}/questions",
        headers=bearer(maths),
        json={"items": [{"question_id": qids[0], "points": "5"}]},
    )
    # A teacher opens their own practice quiz.
    assert (
        await client.post(f"{CBT}/exams/{qz}/publish", headers=bearer(maths))
    ).status_code == 200
    paper = (await client.post(f"{CBT}/exams/{qz}/attempts", headers=bearer(ada))).json()
    q = paper["questions"][0]
    right = [o["id"] for o in q["options"] if o["text"] == "56"]
    await client.put(
        f"{CBT}/attempts/{paper['attempt_id']}/answers",
        headers=bearer(ada),
        json={"answers": [{"item_id": q["item_id"], "answer": right}]},
    )
    result = (
        await client.post(f"{CBT}/attempts/{paper['attempt_id']}/submit", headers=bearer(ada))
    ).json()
    assert (result["results_visible"], result["score"], result["percent"]) == (
        True,
        "5.00",
        "100.00",
    )
    second = await client.post(f"{CBT}/exams/{qz}/attempts", headers=bearer(ada))
    assert second.json()["attempt_no"] == 2

    # A tests and exams policy check: practice may allow retries, tests may not.
    test_body = {
        "subject_id": mth,
        "kind": "test",
        "title": "Not allowed twice",
        "class_ids": [p3],
        "duration_minutes": 10,
        "opens_at": _iso(timedelta(hours=1)),
        "closes_at": _iso(timedelta(hours=2)),
        "max_attempts": 2,
    }
    assert (
        await client.post(f"{CBT}/exams", headers=bearer(maths), json=test_body)
    ).status_code == 422

    # The primary section switches computer-based tests off: nothing new can be written.
    sections = (await client.get(SEC, headers=bearer(d))).json()
    primary = next(s for s in sections if s["name"] == "Primary")
    features = [f for f in primary["features"] if f != "cbt"]
    off = await client.put(
        f"{SEC}/{primary['id']}/features", headers=bearer(d), json={"features": features}
    )
    assert off.status_code == 200, off.text
    blocked = await client.post(
        f"{CBT}/questions", headers=bearer(maths), json={**QUESTIONS[0], "subject_id": mth}
    )
    assert blocked.json()["code"] == "section_feature_off"


async def test_drafts_lists_and_closing(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox
) -> None:
    sc = await _gradebook_school(client, container, mailbox, "cbtdraft")
    maths, principal, teacher, ada = sc["maths"], sc["principal"], sc["teacher"], sc["s1"]
    mth, p3 = sc["subjects"]["MTH"], sc["classes"]["P3"]
    qids = await _questions(client, maths, mth)

    # Only the author or a leader changes a question; retiring keeps it out of new papers.
    other = await client.put(
        f"{CBT}/questions/{qids[4]}", headers=bearer(teacher), json=QUESTIONS[4]
    )
    assert other.status_code == 403
    got = await client.get(f"{CBT}/questions/{qids[4]}", headers=bearer(teacher))
    assert got.json()["answer"] == ["Triangle"]
    retired = await client.post(f"{CBT}/questions/{qids[4]}/retire", headers=bearer(principal))
    assert retired.json()["status"] == "retired"
    again = await client.post(f"{CBT}/questions/{qids[4]}/retire", headers=bearer(principal))
    assert again.json()["status"] == "retired"
    active = await client.get(f"{CBT}/questions", headers=bearer(maths), params={"subject_id": mth})
    assert len(active.json()["items"]) == 4

    body = {
        "subject_id": mth,
        "kind": "test",
        "title": "Mid-term",
        "class_ids": [p3],
        "duration_minutes": 40,
        "opens_at": _iso(timedelta(hours=1)),
        "closes_at": _iso(timedelta(hours=3)),
    }
    exam = (await client.post(f"{CBT}/exams", headers=bearer(maths), json=body)).json()["id"]
    with_retired = await client.put(
        f"{CBT}/exams/{exam}/questions",
        headers=bearer(maths),
        json={"items": [{"question_id": qids[4]}]},
    )
    assert with_retired.json()["code"] == "question_retired"
    upd = {k: v for k, v in body.items() if k != "subject_id"}
    changed = await client.put(
        f"{CBT}/exams/{exam}",
        headers=bearer(maths),
        json={**upd, "title": "Mid-term test", "duration_minutes": 45},
    )
    assert changed.status_code == 200, changed.text
    assert (changed.json()["title"], changed.json()["duration_minutes"]) == ("Mid-term test", 45)
    assert (
        await client.put(f"{CBT}/exams/{exam}", headers=bearer(teacher), json=upd)
    ).status_code == 403
    kind = await client.put(
        f"{CBT}/exams/{exam}", headers=bearer(maths), json={**body, "kind": "exam"}
    )
    assert kind.status_code == 422
    listed = await client.get(f"{CBT}/exams", headers=bearer(teacher), params={"status": "draft"})
    assert [e["title"] for e in listed.json()["items"]] == ["Mid-term test"]
    # A draft can be cancelled; students never see it.
    assert (await client.post(f"{CBT}/exams/{exam}/cancel", headers=bearer(maths))).json()[
        "status"
    ] == "cancelled"
    assert (await client.get(f"{CBT}/my-exams", headers=bearer(ada))).json() == []

    # An open test can be closed early by a leader, after which nobody can start it.
    body["opens_at"] = _iso(-timedelta(minutes=5))
    live = (await client.post(f"{CBT}/exams", headers=bearer(maths), json=body)).json()["id"]
    await client.put(
        f"{CBT}/exams/{live}/questions",
        headers=bearer(maths),
        json={"items": [{"question_id": q} for q in qids[:2]]},
    )
    assert (
        await client.post(f"{CBT}/exams/{live}/publish", headers=bearer(principal))
    ).status_code == 200
    refused = await client.post(f"{CBT}/exams/{live}/cancel", headers=bearer(principal))
    assert refused.json()["code"] == "exam_started"
    assert (
        await client.post(f"{CBT}/exams/{live}/close", headers=bearer(maths))
    ).status_code == 403
    closed = await client.post(f"{CBT}/exams/{live}/close", headers=bearer(principal))
    assert closed.status_code == 200, closed.text
    late = await client.post(f"{CBT}/exams/{live}/attempts", headers=bearer(ada))
    assert late.json()["code"] == "exam_closed"
    mine = (await client.get(f"{CBT}/my-exams", headers=bearer(ada))).json()
    assert [(e["state"], e["can_start"]) for e in mine] == [("closed", False)]
