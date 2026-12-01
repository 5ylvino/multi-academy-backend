"""Results settings, conduct and skills ratings, and the academic record, end to end."""

from __future__ import annotations

from datetime import timedelta

import httpx
import pytest

from app.infrastructure.container import Container
from tests.integration.conftest import Mailbox
from tests.integration.helpers import bearer
from tests.integration.test_finance_flows import _today
from tests.integration.test_gradebook import AS, _gradebook_school
from tests.integration.test_results import _approved

pytestmark = pytest.mark.integration

ACA = "/api/v1/academics"


async def test_settings_ratings_and_record(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox
) -> None:
    sc = await _gradebook_school(client, container, mailbox, "conduct")
    d, principal, vice, teacher, maths = (
        sc[k] for k in ("director", "principal", "vice", "teacher", "maths")
    )
    term, p3 = sc["term_id"], sc["classes"]["P3"]
    ada, bola = sc["s1"]["user_id"], sc["s2"]["user_id"]

    # Results rules: defaults, then the school's own.
    defaults = (await client.get(f"{AS}/settings", headers=bearer(teacher))).json()
    assert defaults == {
        "cumulative": True,
        "class_positions": True,
        "subject_positions": True,
        "pass_mark": "40.00",
    }
    assert (
        await client.patch(f"{AS}/settings", headers=bearer(teacher), json={"cumulative": False})
    ).status_code == 403
    assert (
        await client.patch(f"{AS}/settings", headers=bearer(d), json={"pass_mark": 120})
    ).status_code == 422
    changed = await client.patch(
        f"{AS}/settings", headers=bearer(d), json={"class_positions": False, "pass_mark": 45}
    )
    assert changed.json()["class_positions"] is False
    assert changed.json()["pass_mark"] == "45.00"

    # Traits: the national defaults until the school edits them.
    traits = (await client.get(f"{AS}/traits", headers=bearer(teacher))).json()
    assert traits[0] == {"code": "punctuality", "name": "Punctuality", "domain": "affective"}
    assert {t["domain"] for t in traits} == {"affective", "psychomotor"}
    dup = [traits[0], traits[0]]
    assert (await client.put(f"{AS}/traits", headers=bearer(d), json={"traits": dup})).json()[
        "code"
    ] == "duplicate_trait"
    mine = [
        {"code": "punctuality", "name": "Punctuality", "domain": "affective"},
        {"code": "neatness", "name": "Neatness", "domain": "affective"},
        {"code": "handwriting", "name": "Handwriting", "domain": "psychomotor"},
    ]
    saved = await client.put(f"{AS}/traits", headers=bearer(d), json={"traits": mine})
    assert saved.status_code == 200, saved.text
    assert [t["code"] for t in saved.json()] == ["punctuality", "neatness", "handwriting"]
    moved = [{"code": "neatness", "name": "Neatness", "domain": "psychomotor"}]
    assert (await client.put(f"{AS}/traits", headers=bearer(d), json={"traits": moved})).json()[
        "code"
    ] == "trait_domain_fixed"

    # The class teacher rates; a subject teacher can't.
    def rating(student: str, trait: str, value: int | None) -> dict[str, object]:
        return {"student_id": student, "trait": trait, "rating": value}

    body = {
        "term_id": term,
        "class_id": p3,
        "entries": [
            rating(ada, "punctuality", 5),
            rating(ada, "handwriting", 3),
            rating(bola, "neatness", 4),
        ],
    }
    assert (await client.put(f"{AS}/ratings", headers=bearer(maths), json=body)).status_code == 403
    bad = {**body, "entries": [rating(ada, "singing", 4)]}
    assert (await client.put(f"{AS}/ratings", headers=bearer(teacher), json=bad)).json()[
        "code"
    ] == "unknown_trait"
    assert (
        await client.put(
            f"{AS}/ratings",
            headers=bearer(teacher),
            json={**body, "entries": [rating(ada, "neatness", 6)]},
        )
    ).status_code == 422
    rated = await client.put(f"{AS}/ratings", headers=bearer(teacher), json=body)
    assert rated.status_code == 200, rated.text
    cleared = await client.put(
        f"{AS}/ratings",
        headers=bearer(teacher),
        json={**body, "entries": [rating(bola, "neatness", None)]},
    )
    view = {s["student_id"]: s["ratings"] for s in cleared.json()["students"]}
    assert view[ada] == {"punctuality": 5, "handwriting": 3}
    assert view[bola] == {}
    assert cleared.json()["scale"]["5"] == "Excellent"

    # Released cards carry the ratings and follow the settings (no class position printed).
    await _approved(client, sc, "MTH", enter=maths, approve=principal)
    await _approved(client, sc, "ENG", enter=principal, approve=vice)
    released = await client.post(
        f"{AS}/terms/{term}/classes/{p3}/release", headers=bearer(principal)
    )
    assert released.status_code == 200, released.text
    card = (
        await client.get(f"{AS}/students/{ada}/report-cards/{term}", headers=bearer(sc["s1"]))
    ).json()
    assert card["position"] is None
    assert card["subjects"][0]["position"] is not None
    assert card["ratings"]["affective"] == [
        {"trait": "Punctuality", "rating": 5, "label": "Excellent"},
        {"trait": "Neatness", "rating": None, "label": None},
    ]
    assert card["ratings"]["psychomotor"] == [
        {"trait": "Handwriting", "rating": 3, "label": "Good"}
    ]
    late = await client.put(f"{AS}/ratings", headers=bearer(teacher), json=body)
    assert late.json()["code"] == "results_released"

    # The academic record: cards released here and earlier results entered by a leader.
    record_url = f"{AS}/students/{ada}/record"
    mine_now = (await client.get(record_url, headers=bearer(sc["s1"]))).json()
    assert [t["term_id"] for t in mine_now["terms"]] == [term]
    assert mine_now["historical"] == []
    assert (
        await client.get(f"{AS}/students/{bola}/record", headers=bearer(sc["s1"]))
    ).status_code == 403
    earlier = {
        "school_name": "Bright Future Primary School",
        "session_label": "2024/2025",
        "term_label": "Third Term",
        "level_label": "Primary 2",
        "subjects": [{"subject": "Mathematics", "score": "71.5", "grade": "a"}],
        "average": "68",
    }
    assert (
        await client.post(
            f"{AS}/students/{ada}/historical-results", headers=bearer(teacher), json=earlier
        )
    ).status_code == 403
    added = await client.post(
        f"{AS}/students/{ada}/historical-results", headers=bearer(principal), json=earlier
    )
    assert added.status_code == 201, added.text
    # Typed-in records aren't linked to terms or subjects here, so they never count.
    assert added.json()["subjects"] == [
        {"subject": "Mathematics", "score": "71.50", "grade": "A", "subject_id": None}
    ]
    assert added.json()["term_id"] is None
    seen = (await client.get(record_url, headers=bearer(sc["s1"]))).json()["historical"]
    assert [h["school_name"] for h in seen] == ["Bright Future Primary School"]
    record_id = added.json()["id"]
    voided = await client.post(
        f"{AS}/students/{ada}/historical-results/{record_id}/void",
        headers=bearer(principal),
        json={"reason": "Entered against the wrong student"},
    )
    assert voided.json()["voided"] is True
    assert (await client.get(record_url, headers=bearer(sc["s1"]))).json()["historical"] == []
    staff_view = (await client.get(record_url, headers=bearer(principal))).json()["historical"]
    assert staff_view[0]["void_reason"] == "Entered against the wrong student"

    # Promotion uses the school's pass mark when none is given.
    nxt = await client.post(
        f"{ACA}/sessions",
        headers=bearer(d),
        json={
            "name": "Next session",
            "starts_on": str(_today() + timedelta(days=210)),
            "ends_on": str(_today() + timedelta(days=560)),
        },
    )
    assert nxt.status_code == 201, nxt.text
    sheet = await client.get(
        f"/api/v1/promotions/classes/{p3}",
        headers=bearer(principal),
        params={"session_id": sc["session_id"]},
    )
    assert sheet.json()["pass_mark"] == "45.00", sheet.text

    log = await client.get(
        "/api/v1/audit-events", headers=bearer(d), params={"action": "assessment."}
    )
    actions = {e["action"] for e in log.json()["items"]}
    assert {
        "assessment.policy_changed",
        "assessment.traits_changed",
        "assessment.ratings_saved",
        "assessment.historical_result_added",
        "assessment.historical_result_voided",
    } <= actions
