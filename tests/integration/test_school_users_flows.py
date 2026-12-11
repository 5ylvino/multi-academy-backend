"""Inviting staff and students, accepting invites, and listing school accounts."""

from __future__ import annotations

import httpx
import pytest

from app.infrastructure.container import Container
from tests.integration.conftest import Mailbox
from tests.integration.helpers import SECTION_ROLES, bearer, register_and_verify, section_id

pytestmark = pytest.mark.integration

STAFF_PASSWORD = "Teacher-Passphrase-2026"


async def invite(
    client: httpx.AsyncClient,
    session: dict[str, str],
    *,
    email: str,
    roles: list[str],
    capabilities: list[str] | None = None,
) -> httpx.Response:
    body: dict[str, object] = {
        "email": email,
        "full_name": "Chidi Okafor",
        "roles": roles,
        "capabilities": capabilities or [],
    }
    if set(roles) & SECTION_ROLES:
        level = "jss1" if set(roles) & {"principal", "vice_principal"} else "p4"
        body["section_ids"] = [await section_id(client, session, level)]
    return await client.post("/api/v1/users", headers=bearer(session), json=body)


async def test_invite_accept_and_sign_in(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox
) -> None:
    director = await register_and_verify(
        client, container, mailbox, slug="unity", email="head@unity.ng"
    )
    resp = await invite(client, director, email="chidi@unity.ng", roles=["subject_teacher"])
    assert resp.status_code == 201, resp.text
    assert resp.json()["status"] == "pending"

    # A pending account can't sign in before the invite is accepted.
    early = await client.post(
        "/api/v1/auth/sign-in",
        json={"school": "unity", "email": "chidi@unity.ng", "password": STAFF_PASSWORD},
    )
    assert early.status_code == 401

    await container.outbox.run_once()
    token = mailbox.last_invite_token("chidi@unity.ng")

    # The invitation page greets the person by name, from the right school, without their email.
    preview = await client.post("/api/v1/schools/unity/invites/preview", json={"token": token})
    assert preview.status_code == 200, preview.text
    assert preview.json() == {
        "school_name": "Unity Academy",
        "full_name": "Chidi Okafor",
        "roles": ["subject_teacher"],
        "state": "pending",
    }
    bogus = await client.post("/api/v1/schools/unity/invites/preview", json={"token": "x" * 32})
    assert bogus.status_code == 404

    weak = await client.post(
        "/api/v1/schools/unity/invites/accept", json={"token": token, "password": "password12"}
    )
    assert weak.status_code == 422

    accepted = await client.post(
        "/api/v1/schools/unity/invites/accept", json={"token": token, "password": STAFF_PASSWORD}
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["roles"] == ["subject_teacher"]

    again = await client.post(
        "/api/v1/schools/unity/invites/accept", json={"token": token, "password": STAFF_PASSWORD}
    )
    assert again.status_code in (404, 409)
    used = await client.post("/api/v1/schools/unity/invites/preview", json={"token": token})
    assert used.json()["state"] == "used"

    signed_in = await client.post(
        "/api/v1/auth/sign-in",
        json={"school": "unity", "email": "chidi@unity.ng", "password": STAFF_PASSWORD},
    )
    assert signed_in.status_code == 200, signed_in.text


async def test_invite_token_is_school_bound(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox
) -> None:
    a = await register_and_verify(client, container, mailbox, slug="alpha", email="h@alpha.ng")
    await register_and_verify(client, container, mailbox, slug="beta", email="h@beta.ng")
    assert (await invite(client, a, email="t@alpha.ng", roles=["class_teacher"])).status_code == 201
    await container.outbox.run_once()
    token = mailbox.last_invite_token("t@alpha.ng")
    wrong_school = await client.post(
        "/api/v1/schools/beta/invites/accept", json={"token": token, "password": STAFF_PASSWORD}
    )
    assert wrong_school.status_code == 404


async def test_duplicate_and_privileged_invites(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox
) -> None:
    director = await register_and_verify(
        client, container, mailbox, slug="crest", email="head@crest.ng"
    )
    assert (await invite(client, director, email="x@crest.ng", roles=["bursar"])).status_code == 201
    dup = await invite(client, director, email="X@crest.ng", roles=["bursar"])
    assert dup.status_code == 409

    bad_role = await invite(client, director, email="y@crest.ng", roles=["wizard"])
    assert bad_role.status_code == 422

    # A teacher can't invite anyone.
    await invite(client, director, email="t@crest.ng", roles=["subject_teacher"])
    await container.outbox.run_once()
    teacher = await client.post(
        "/api/v1/schools/crest/invites/accept",
        json={"token": mailbox.last_invite_token("t@crest.ng"), "password": STAFF_PASSWORD},
    )
    forbidden = await invite(client, teacher.json(), email="z@crest.ng", roles=["student"])
    assert forbidden.status_code == 403


async def test_list_users_filters_and_paginates(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox
) -> None:
    director = await register_and_verify(
        client, container, mailbox, slug="maple", email="head@maple.ng"
    )
    for i in range(5):
        r = await invite(client, director, email=f"s{i}@maple.ng", roles=["student"])
        assert r.status_code == 201, r.text
    await invite(client, director, email="teach@maple.ng", roles=["class_teacher"])

    students = await client.get(
        "/api/v1/users", params={"role": "student", "limit": 2}, headers=bearer(director)
    )
    assert students.status_code == 200, students.text
    first = students.json()
    assert len(first["items"]) == 2
    assert first["page"]["next_cursor"]

    seen = {u["email"] for u in first["items"]}
    cursor = first["page"]["next_cursor"]
    while cursor:
        page = await client.get(
            "/api/v1/users",
            params={"role": "student", "limit": 2, "cursor": cursor},
            headers=bearer(director),
        )
        body = page.json()
        seen |= {u["email"] for u in body["items"]}
        cursor = body["page"]["next_cursor"]
    assert seen == {f"s{i}@maple.ng" for i in range(5)}

    search = await client.get("/api/v1/users", params={"q": "teach@"}, headers=bearer(director))
    assert [u["email"] for u in search.json()["items"]] == ["teach@maple.ng"]

    bad_cursor = await client.get(
        "/api/v1/users", params={"cursor": "!!!"}, headers=bearer(director)
    )
    assert bad_cursor.status_code == 422


async def _accept(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox, slug: str, email: str
) -> dict[str, str]:
    await container.outbox.run_once()
    resp = await client.post(
        f"/api/v1/schools/{slug}/invites/accept",
        json={"token": mailbox.last_invite_token(email), "password": STAFF_PASSWORD},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


async def test_lookup_lets_each_role_find_only_who_its_work_needs(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox
) -> None:
    director = await register_and_verify(
        client, container, mailbox, slug="cedar", email="head@cedar.ng"
    )
    for email, roles in [
        ("ada@cedar.ng", ["student"]),
        ("mum@cedar.ng", ["parent"]),
        ("gate@cedar.ng", ["guard"]),
        ("tutor@cedar.ng", ["subject_teacher"]),
    ]:
        assert (await invite(client, director, email=email, roles=roles)).status_code == 201
    guard = await _accept(client, container, mailbox, "cedar", "gate@cedar.ng")
    teacher = await _accept(client, container, mailbox, "cedar", "tutor@cedar.ng")

    async def look(who: dict[str, str], **params: str) -> httpx.Response:
        return await client.get("/api/v1/users/lookup", params=params, headers=bearer(who))

    # The guard can't browse the directory, but can find a student by name at the gate.
    assert (await client.get("/api/v1/users", headers=bearer(guard))).status_code == 403
    found = await look(guard, kind="student", q="Chidi")
    assert found.status_code == 200, found.text
    items = found.json()["items"]
    assert [i["roles"] for i in items] == [["student"]]
    assert "email" not in items[0]
    # ...and fellow staff, but not parents or the messaging list.
    staff = await look(guard, kind="staff", q="Chidi")
    assert {r for i in staff.json()["items"] for r in i["roles"]} <= {"guard", "subject_teacher"}
    assert (await look(guard, kind="parent", q="Chidi")).status_code == 403
    assert (await look(guard, kind="contact", q="Chidi")).status_code == 403

    # A teacher writes to staff and parents, but only within their section: this parent's
    # child isn't in the teacher's classes, so only staff come back.
    contacts = await look(teacher, kind="contact", q="Chidi")
    assert contacts.status_code == 200, contacts.text
    assert all("parent" not in i["roles"] for i in contacts.json()["items"])

    # The director finds anyone; `active` leaves out people who haven't accepted yet.
    every = await look(director, kind="contact", q="Chidi")
    assert any("parent" in i["roles"] for i in every.json()["items"])
    active = await look(director, kind="contact", q="Chidi", active="true")
    assert all(i["status"] == "active" for i in active.json()["items"])
    assert all("parent" not in i["roles"] for i in active.json()["items"])

    # A parent writing to the school finds staff who have joined, never other families.
    parent = await _accept(client, container, mailbox, "cedar", "mum@cedar.ng")
    school = await look(parent, kind="contact", q="Chidi")
    assert school.status_code == 200, school.text
    school_items = school.json()["items"]
    assert school_items
    assert all(i["status"] == "active" for i in school_items)
    assert all(not {"parent", "student"} & set(i["roles"]) for i in school_items)
    assert (await look(parent, kind="contact", q="Chidi", role="parent")).status_code == 422
    assert (await look(parent, kind="student", q="Chidi")).status_code == 403
    assert (await look(parent, kind="staff", q="Chidi")).status_code == 403

    assert (await look(director, kind="student", q="C")).status_code == 422
    assert (await look(director, kind="wizard", q="Chidi")).status_code == 422
    assert (await look(director, kind="student", q="Chidi", role="guard")).status_code == 422
