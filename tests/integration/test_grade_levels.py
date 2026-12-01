"""A school's levels: read by everyone, added, renamed, re-ordered and retired by leaders."""

from __future__ import annotations

import httpx
import pytest

from app.infrastructure.container import Container
from tests.integration.conftest import Mailbox
from tests.integration.helpers import bearer, register_and_verify, section_id
from tests.integration.test_finance_flows import _member

pytestmark = pytest.mark.integration

GL = "/api/v1/grade-levels"


async def test_levels_are_kept_by_the_school(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox
) -> None:
    d = await register_and_verify(client, container, mailbox, slug="levels", email="h@levels.ng")
    h = bearer(d)
    listed = (await client.get(GL, headers=h)).json()
    assert [g["code"] for g in listed][:3] == ["p1", "p2", "p3"]
    assert [g["ordinal"] for g in listed] == list(range(1, 13))
    teacher = await _member(
        client,
        container,
        mailbox,
        d,
        slug="levels",
        email="t@levels.ng",
        role="class_teacher",
        name="Tolu Teacher",
    )
    assert len((await client.get(GL, headers=bearer(teacher))).json()) == 12

    primary = await section_id(client, d, "p1")
    body = {"code": "kg", "name": "Kindergarten", "stage": "early_childhood", "section_id": primary}
    assert (await client.post(GL, headers=bearer(teacher), json=body)).status_code == 403
    added = await client.post(GL, headers=h, json=body)
    assert added.status_code == 201, added.text
    assert [g["code"] for g in added.json()][:2] == ["kg", "p1"]
    again = await client.post(GL, headers=h, json={**body, "after": "p6"})
    assert again.status_code == 409
    year7 = await client.post(
        GL,
        headers=h,
        json={
            "code": "p7",
            "name": "Primary 7",
            "stage": "primary",
            "section_id": primary,
            "after": "p6",
        },
    )
    assert [g["code"] for g in year7.json()][6:8] == ["p6", "p7"]

    renamed = await client.patch(f"{GL}/kg", headers=h, json={"name": "Pre-Primary"})
    assert next(g for g in renamed.json() if g["code"] == "kg")["name"] == "Pre-Primary"

    codes = [g["code"] for g in renamed.json()]
    flipped = [codes[1], codes[0], *codes[2:]]
    reordered = await client.put(f"{GL}/order", headers=h, json={"codes": flipped})
    assert [g["code"] for g in reordered.json()] == flipped
    bad = await client.put(f"{GL}/order", headers=h, json={"codes": flipped[1:]})
    assert bad.status_code == 422

    # A level with an active class can't be retired; an empty one can, and comes back.
    k = await client.post(
        "/api/v1/academics/classes",
        headers=h,
        json={"name": "P7 Gold", "code": "P7G", "grade_level": "p7"},
    )
    assert k.status_code == 201, k.text
    busy = await client.post(f"{GL}/p7/retire", headers=h)
    assert (busy.status_code, busy.json()["code"]) == (409, "level_has_classes")
    retired = await client.post(f"{GL}/kg/retire", headers=h)
    assert retired.json()["active"] is False
    assert "kg" not in [g["code"] for g in (await client.get(GL, headers=h)).json()]
    everything = await client.get(GL, headers=h, params={"include_retired": "true"})
    assert "kg" in [g["code"] for g in everything.json()]
    unknown = await client.post(
        "/api/v1/academics/classes",
        headers=h,
        json={"name": "KG A", "code": "KGA", "grade_level": "kg"},
    )
    assert unknown.status_code == 422
    assert (await client.post(f"{GL}/kg/restore", headers=h)).json()["active"] is True

    sections = (await client.get("/api/v1/academics/sections", headers=h)).json()
    assert "kg" in sections[0]["levels"]

    log = await client.get(
        "/api/v1/audit-events", headers=h, params={"action": "academics.grade_level"}
    )
    actions = {e["action"] for e in log.json()["items"]}
    assert {
        "academics.grade_level_added",
        "academics.grade_level_changed",
        "academics.grade_level_retired",
        "academics.grade_level_restored",
    } <= actions
