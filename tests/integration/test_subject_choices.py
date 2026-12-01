"""Electives and subject combinations, end to end: who takes what drives sheets and timetables."""

from __future__ import annotations

import httpx
import pytest

from app.infrastructure.container import Container
from tests.integration.conftest import Mailbox
from tests.integration.helpers import bearer
from tests.integration.test_gradebook import _gradebook_school

pytestmark = pytest.mark.integration

ACA = "/api/v1/academics"
AS = "/api/v1/assessment"
TT = "/api/v1/timetables"


async def test_electives_and_combinations(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox
) -> None:
    sc = await _gradebook_school(client, container, mailbox, "electives")
    d, principal = sc["director"], sc["principal"]
    h = bearer(d)
    p3 = sc["classes"]["P3"]
    s1, s2 = sc["s1"]["user_id"], sc["s2"]["user_id"]
    electives = {}
    for code, name in (("LIT", "Literature"), ("BIO", "Biology")):
        r = await client.post(
            f"{ACA}/subjects",
            headers=h,
            json={"name": name, "code": code, "grade_level": "p3", "elective": True},
        )
        assert r.status_code == 201, r.text
        assert r.json()["elective"] is True
        electives[code] = r.json()["id"]
        link = await client.put(
            f"{ACA}/classes/{p3}/subjects/{electives[code]}", headers=h, json={}
        )
        assert link.status_code == 200, link.text
    lit, bio, mth = electives["LIT"], electives["BIO"], sc["subjects"]["MTH"]

    # A combination lists electives only, by code; names are unique.
    core = await client.post(
        f"{ACA}/combinations", headers=h, json={"name": "Arts", "subject_codes": ["MTH"]}
    )
    assert (core.status_code, core.json()["code"]) == (422, "not_an_elective"), core.text
    arts = await client.post(
        f"{ACA}/combinations",
        headers=h,
        json={"name": "Arts", "subject_codes": ["lit"], "description": "Humanities"},
    )
    assert arts.status_code == 201, arts.text
    assert arts.json()["subject_codes"] == ["LIT"]
    again = await client.post(
        f"{ACA}/combinations", headers=h, json={"name": "arts", "subject_codes": ["BIO"]}
    )
    assert (again.status_code, again.json()["code"]) == (409, "combination_name_taken")
    assert (
        await client.post(
            f"{ACA}/combinations",
            headers=bearer(sc["maths"]),
            json={"name": "Science", "subject_codes": ["BIO"]},
        )
    ).status_code == 403

    # Ada follows Arts; Bola takes Biology on its own. Core subjects can't be picked.
    url = f"{ACA}/classes/{p3}/subject-choices"
    stray = await client.put(url, headers=h, json={"student_ids": [s2], "subject_ids": [mth]})
    assert (stray.status_code, stray.json()["code"]) == (422, "not_a_class_elective")
    outsider = await client.put(
        url, headers=h, json={"student_ids": [sc["s3"]["user_id"]], "subject_ids": [bio]}
    )
    assert (outsider.status_code, outsider.json()["code"]) == (422, "not_in_class")
    r = await client.put(
        url, headers=h, json={"student_ids": [s1], "combination_id": arts.json()["id"]}
    )
    assert r.status_code == 200, r.text
    r = await client.put(url, headers=h, json={"student_ids": [s2], "subject_ids": [bio]})
    view = {s["student_id"]: s for s in r.json()["students"]}
    assert view[s1]["combination_name"] == "Arts"
    assert view[s1]["subject_ids"] == [lit]
    assert view[s2]["combination_id"] is None
    assert view[s2]["subject_ids"] == [bio]
    assert [e["code"] for e in r.json()["electives"]] == ["BIO", "LIT"]

    # Score sheets list only the students taking the subject.
    term = sc["term_id"]

    async def sheet(subject: str) -> httpx.Response:
        return await client.get(
            f"{AS}/sheet",
            headers=bearer(principal),
            params={"term_id": term, "class_id": p3, "subject_id": subject},
        )

    assert [s["student_id"] for s in (await sheet(lit)).json()["students"]] == [s1]
    assert len((await sheet(mth)).json()["students"]) == 2
    lit_sheet = (await sheet(lit)).json()
    part = lit_sheet["components"][0]["id"]
    wrong = await client.put(
        f"{AS}/sheet/marks",
        headers=bearer(principal),
        json={
            "term_id": term,
            "class_id": p3,
            "subject_id": lit,
            "entries": [{"student_id": s2, "component_id": part, "score": 5}],
        },
    )
    assert (wrong.status_code, wrong.json()["code"]) == (422, "not_taking_subject"), wrong.text

    # Electives run side by side in a block; a core period can't overlap them.
    block = [
        {"day": 2, "start": "10:00", "end": "10:40", "subject_id": lit},
        {
            "day": 2,
            "start": "10:00",
            "end": "10:40",
            "subject_id": bio,
            "meeting_url": "https://us02web.zoom.us/j/123456789",
        },
    ]
    clash = await client.put(
        f"{TT}/classes/{p3}",
        headers=bearer(principal),
        json={"periods": [*block, {"day": 2, "start": "10:20", "end": "11:00", "subject_id": mth}]},
    )
    assert (clash.status_code, clash.json()["code"]) == (409, "periods_overlap"), clash.text
    phishing = [{**block[1], "meeting_url": "https://zoom.us.example.com/j/1"}]
    bad = await client.put(
        f"{TT}/classes/{p3}", headers=bearer(principal), json={"periods": phishing}
    )
    assert (bad.status_code, bad.json()["code"]) == (422, "meeting_link_not_allowed")
    saved = await client.put(
        f"{TT}/classes/{p3}", headers=bearer(principal), json={"periods": block}
    )
    assert saved.status_code == 200, saved.text
    assert all(p["elective"] for p in saved.json()["periods"])
    ada = (await client.get(f"{TT}/me", headers=bearer(sc["s1"]))).json()["periods"]
    assert [p["subject_name"] for p in ada] == ["Literature"]
    bola = (await client.get(f"{TT}/me", headers=bearer(sc["s2"]))).json()["periods"]
    assert [(p["subject_name"], p["meeting_url"]) for p in bola] == [
        ("Biology", "https://us02web.zoom.us/j/123456789")
    ]

    # A subject can be renamed or turned core; a retired combination can't be assigned.
    patched = await client.patch(
        f"{ACA}/subjects/{bio}", headers=h, json={"name": "Biology (Life Science)"}
    )
    assert patched.json()["name"] == "Biology (Life Science)"
    retired = await client.patch(
        f"{ACA}/combinations/{arts.json()['id']}", headers=h, json={"active": False}
    )
    assert retired.json()["active"] is False
    assert (await client.get(f"{ACA}/combinations", headers=h)).json() == []
    gone = await client.put(
        url, headers=h, json={"student_ids": [s1], "combination_id": arts.json()["id"]}
    )
    assert gone.status_code == 422
    log = await client.get(
        "/api/v1/audit-events", headers=h, params={"action": "academics.subject_choices_set"}
    )
    assert len(log.json()["items"]) == 2
