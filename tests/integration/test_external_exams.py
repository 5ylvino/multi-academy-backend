"""External examinations: bodies, a sitting, entries, a results import and the headline figure."""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest

from app.infrastructure.container import Container
from tests.integration.conftest import Mailbox
from tests.integration.helpers import bearer
from tests.integration.test_gradebook import _gradebook_school

pytestmark = pytest.mark.integration

ACA = "/api/v1/academics"
X = "/api/v1/external-exams"


async def test_external_exam_round_trip(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox
) -> None:
    sc = await _gradebook_school(client, container, mailbox, "waec")
    d, head, teacher = sc["director"], sc["principal"], sc["maths"]
    h = bearer(d)
    ada, bola, chidi = (sc[k]["user_id"] for k in ("s1", "s2", "s3"))
    mth, eng = sc["subjects"]["MTH"], sc["subjects"]["ENG"]
    p3 = sc["classes"]["P3"]
    year = datetime.now(UTC).year + 1

    # Literature is an elective only Ada takes.
    lit = await client.post(
        f"{ACA}/subjects",
        headers=h,
        json={"name": "Literature", "code": "LIT", "grade_level": "p3", "elective": True},
    )
    lit_id = lit.json()["id"]
    assert (
        await client.put(f"{ACA}/classes/{p3}/subjects/{lit_id}", headers=h, json={})
    ).status_code == 200
    chose = await client.put(
        f"{ACA}/classes/{p3}/subject-choices",
        headers=h,
        json={"student_ids": [ada], "subject_ids": [lit_id]},
    )
    assert chose.status_code == 200, chose.text

    # The common Nigerian bodies are there at first use; schools add their own.
    assert (await client.get(f"{X}/bodies", headers=bearer(teacher))).status_code == 403
    bodies = (await client.get(f"{X}/bodies", headers=h)).json()
    assert [b["code"] for b in bodies] == ["BECE", "JAMB", "NABTEB", "NECO", "WAEC"]
    waec = next(b["id"] for b in bodies if b["code"] == "WAEC")
    dup = await client.post(f"{X}/bodies", headers=h, json={"code": "waec", "name": "Again"})
    assert dup.json()["code"] == "body_code_taken"
    camb = await client.post(
        f"{X}/bodies", headers=h, json={"code": "CAIE", "name": "Cambridge International"}
    )
    assert camb.status_code == 201, camb.text

    # A sitting: 2 or 3 subjects, credits in English and Mathematics count.
    sitting = {
        "body_id": waec,
        "name": "WASSCE for school candidates",
        "year": year,
        "grading": "nine_point",
        "grade_levels": ["p3"],
        "min_subjects": 2,
        "max_subjects": 3,
        "required_codes": ["eng", "mth"],
        "credits_needed": 2,
    }
    unknown = await client.post(X, headers=h, json={**sitting, "grade_levels": ["ss9"]})
    assert unknown.status_code == 422
    made = await client.post(X, headers=h, json=sitting)
    assert made.status_code == 201, made.text
    exam = made.json()
    assert (exam["required_codes"], exam["status"], exam["body_code"]) == (
        ["ENG", "MTH"],
        "open",
        "WAEC",
    )
    eid = exam["id"]
    entries = f"{X}/{eid}/entries"

    # Entries: subjects the student takes, at an eligible level, numbers unique.
    async def enter(who: dict[str, str], body: dict[str, object]) -> httpx.Response:
        return await client.post(entries, headers=bearer(who), json=body)

    first = await enter(
        d, {"student_id": ada, "subject_ids": [mth, eng, lit_id], "candidate_number": "4250101001"}
    )
    assert first.status_code == 201, first.text
    assert (await enter(d, {"student_id": bola, "subject_ids": [mth]})).json()["code"] == (
        "subject_count"
    )
    assert (await enter(d, {"student_id": bola, "subject_ids": [mth, eng, lit_id]})).json()[
        "code"
    ] == "subject_not_taken"
    assert (
        await enter(
            d, {"student_id": bola, "subject_ids": [mth, eng], "candidate_number": "4250101001"}
        )
    ).json()["code"] == "candidate_number_taken"
    assert (await enter(d, {"student_id": chidi, "subject_ids": [mth, eng]})).json()[
        "code"
    ] == "level_not_eligible"
    # The head teacher manages exams for their own section only.
    assert (await enter(head, {"student_id": chidi, "subject_ids": [mth, eng]})).status_code == 403
    second = await enter(head, {"student_id": bola, "subject_ids": [mth, eng]})
    assert second.status_code == 201, second.text
    assert (await enter(d, {"student_id": bola, "subject_ids": [mth, eng]})).json()["code"] == (
        "already_entered"
    )
    numbered = await client.patch(
        f"{X}/entries/{second.json()['id']}", headers=h, json={"candidate_number": "4250101002"}
    )
    assert numbered.json()["candidate_number"] == "4250101002"

    # Registration closes; results can still come in.
    closed = await client.patch(f"{X}/{eid}", headers=h, json={"open_registration": False})
    assert closed.json()["status"] == "closed"
    late = await enter(d, {"student_id": bola, "subject_ids": [mth, eng]})
    assert late.json()["code"] == "exam_closed"

    results = f"{X}/{eid}/results"
    rows = [
        {"candidate_number": "4250101001", "subject_code": "MTH", "grade": "B3"},
        {"candidate_number": "4250101001", "subject_code": "ENG", "grade": "c6"},
        {"candidate_number": "4250101001", "subject_code": "LIT", "grade": "F9"},
        {"candidate_number": "4250101002", "subject_code": "MTH", "grade": "A1"},
        {"candidate_number": "4250101002", "subject_code": "ENG", "grade": "D7"},
    ]
    stranger = await client.post(
        results,
        headers=h,
        json={"rows": [*rows, {"candidate_number": "9999", "subject_code": "MTH", "grade": "A1"}]},
    )
    assert (stranger.json()["code"], stranger.json()["details"]["row"]) == ("candidate_unknown", 6)
    bad_grade = await client.post(results, headers=h, json={"rows": [{**rows[0], "grade": "G1"}]})
    assert bad_grade.json()["code"] == "grade_unknown"
    not_entered = await client.post(
        results, headers=h, json={"rows": [{**rows[3], "subject_code": "LIT"}]}
    )
    assert not_entered.json()["code"] == "subject_not_entered"
    # Nothing from the rejected imports was kept.
    detail = (await client.get(f"{X}/{eid}", headers=h)).json()
    assert detail["summary"]["with_results"] == 0
    recorded = await client.post(results, headers=h, json={"rows": rows})
    assert recorded.json() == {"recorded": 5}

    detail = (await client.get(f"{X}/{eid}", headers=h)).json()
    summary = detail["summary"]
    assert (summary["candidates"], summary["with_results"], summary["meeting_target"]) == (2, 2, 1)
    assert summary["target_rate"] == "50.0"
    by_code = {s["subject_code"]: (s["sat"], s["credits"]) for s in summary["subjects"]}
    assert by_code == {"ENG": (2, 1), "LIT": (1, 0), "MTH": (2, 2)}
    ada_entry = next(e for e in detail["entries"] if e["student_id"] == ada)
    assert ada_entry["meets_target"] is True
    assert [(r["subject_code"], r["grade"], r["credit"]) for r in ada_entry["results"]] == [
        ("MTH", "B3", True),
        ("ENG", "C6", True),
        ("LIT", "F9", False),
    ]

    # The student sees their own results; classmates don't.
    own = await client.get(f"{X}/students/{ada}", headers=bearer(sc["s1"]))
    assert own.status_code == 200, own.text
    assert own.json()[0]["exam"]["name"] == "WASSCE for school candidates"
    assert own.json()[0]["entry"]["meets_target"] is True
    assert (await client.get(f"{X}/students/{ada}", headers=bearer(sc["s2"]))).status_code == 403

    # A UTME-style sitting adds up scores.
    jamb = next(b["id"] for b in bodies if b["code"] == "JAMB")
    utme = await client.post(
        X,
        headers=h,
        json={
            **sitting,
            "body_id": jamb,
            "name": "UTME",
            "grading": "score_100",
            "min_subjects": 2,
            "max_subjects": 2,
            "required_codes": [],
            "credits_needed": 0,
        },
    )
    uid = utme.json()["id"]
    assert (
        await client.post(
            f"{X}/{uid}/entries",
            headers=h,
            json={"student_id": ada, "subject_ids": [mth, eng], "candidate_number": "JAMB0001"},
        )
    ).status_code == 201
    scored = await client.post(
        f"{X}/{uid}/results",
        headers=h,
        json={
            "rows": [
                {"candidate_number": "JAMB0001", "subject_code": "MTH", "grade": "71"},
                {"candidate_number": "JAMB0001", "subject_code": "ENG", "grade": "64"},
            ]
        },
    )
    assert scored.status_code == 200, scored.text
    utme_entry = (await client.get(f"{X}/{uid}", headers=h)).json()["entries"][0]
    assert utme_entry["total"] == 135
    listed = (await client.get(X, headers=h, params={"year": year})).json()
    assert {e["name"]: e["candidates"] for e in listed} == {
        "UTME": 1,
        "WASSCE for school candidates": 2,
    }

    trail = await client.get(
        "/api/v1/audit-events",
        headers=h,
        params={"action": "external_exams.results_recorded"},
    )
    assert len(trail.json()["items"]) == 2
