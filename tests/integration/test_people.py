"""People's records, students without email, admission-number sign-in, old-system passwords."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import asyncpg
import httpx
import pytest

from app.infrastructure.container import Container
from tests.integration.conftest import Mailbox
from tests.integration.helpers import bearer
from tests.integration.test_finance_flows import _school

pytestmark = pytest.mark.integration

P = "/api/v1/people"
SIGN_IN = "/api/v1/auth/sign-in"
# The old system's scrypt hash of "Secret#123".
LEGACY = (
    "scrypt$14$8$1$d353b09b1460914a80b79b75852367ed$Ry7x+BUiJPede2q3VUocpi69yY45soos8VVGIMSg7yY="
)


async def test_students_without_email_and_records(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox, owner_dsn: str
) -> None:
    sc = await _school(client, container, mailbox, "people")
    d, teacher, ada = sc["director"], sc["teacher"], sc["s1"]
    year = (datetime.now(UTC).date() - timedelta(days=90)).year  # the session's start year

    # A student with no email: the school gets an issued number and a one-time password.
    added = await client.post(
        f"{P}/students",
        headers=bearer(d),
        json={"full_name": "  Emeka   Nwosu ", "gender": "male", "phone": "0803 123 4567"},
    )
    assert added.status_code == 201, added.text
    a = added.json()
    emeka = a["student"]
    assert (emeka["full_name"], emeka["email"], emeka["roles"]) == (
        "Emeka Nwosu",
        None,
        ["student"],
    )
    assert emeka["admission_no"] == a["sign_in_with"] == f"{year}/0001"
    assert emeka["phone"] == "+2348031234567"
    assert len(a["temporary_password"]) == 14
    second = await client.post(
        f"{P}/students", headers=bearer(d), json={"full_name": "Ngozi Eze", "admission_no": "ab-7"}
    )
    assert second.json()["student"]["admission_no"] == "AB-7"
    taken = await client.post(
        f"{P}/students", headers=bearer(d), json={"full_name": "Copy", "admission_no": "AB-7"}
    )
    assert taken.json()["code"] == "admission_no_taken"
    assert (
        await client.post(f"{P}/students", headers=bearer(teacher), json={"full_name": "X"})
    ).status_code == 403

    # They sign in with the admission number (any case); mistakes don't say which part was wrong.
    body = {"school": "people", "admission_no": emeka["admission_no"].lower()}
    wrong = await client.post(SIGN_IN, json={**body, "password": "not-it-at-all"})
    assert wrong.status_code == 401
    assert wrong.json()["title"] == "Admission number or password is incorrect."
    both = await client.post(
        SIGN_IN, json={**body, "email": "x@people.ng", "password": a["temporary_password"]}
    )
    assert both.status_code == 422
    signed = await client.post(SIGN_IN, json={**body, "password": a["temporary_password"]})
    assert signed.status_code == 200, signed.text
    me = signed.json()
    whoami = (await client.get("/api/v1/auth/me", headers=bearer(me))).json()
    assert (whoami["email"], whoami["full_name"]) == (None, "Emeka Nwosu")
    # Staff can't sign in by admission number, and nobody else's number works for them.
    ghost = await client.post(
        SIGN_IN, json={"school": "people", "admission_no": "NOPE-1", "password": "x" * 12}
    )
    assert ghost.status_code == 401

    # Records: the student reads theirs and changes only their phone and address.
    mine = await client.get(f"{P}/{emeka['user_id']}", headers=bearer(me))
    assert mine.json()["gender"] == "male"
    own = await client.patch(
        f"{P}/{emeka['user_id']}", headers=bearer(me), json={"address": " 12  Allen Avenue "}
    )
    assert own.json()["address"] == "12 Allen Avenue"
    assert (
        await client.patch(f"{P}/{emeka['user_id']}", headers=bearer(me), json={"gender": "female"})
    ).status_code == 403
    assert (await client.get(f"{P}/{ada['user_id']}", headers=bearer(me))).status_code == 403

    # Staff change records; a student without email keeps an admission number.
    patched = await client.patch(
        f"{P}/{ada['user_id']}",
        headers=bearer(d),
        json={"admission_no": "2019/0007", "date_of_birth": "2015-03-02", "phone": None},
    )
    assert patched.status_code == 200, patched.text
    assert (patched.json()["admission_no"], patched.json()["date_of_birth"]) == (
        "2019/0007",
        "2015-03-02",
    )
    clear = await client.patch(
        f"{P}/{emeka['user_id']}", headers=bearer(d), json={"admission_no": None}
    )
    assert clear.status_code == 422
    future = await client.patch(
        f"{P}/{ada['user_id']}", headers=bearer(d), json={"date_of_birth": "2999-01-01"}
    )
    assert future.status_code == 422
    staff_number = await client.patch(
        f"{P}/{teacher['user_id']}", headers=bearer(d), json={"admission_no": "T-1"}
    )
    assert staff_number.status_code == 422
    staff_email = await client.patch(
        f"{P}/{teacher['user_id']}", headers=bearer(d), json={"email": "new@people.ng"}
    )
    assert staff_email.json()["code"] == "email_locked"
    found = await client.get("/api/v1/users?q=2019/0007", headers=bearer(d))
    assert [u["id"] for u in found.json()["items"]] == [ada["user_id"]]

    # A student without email can't be made staff until they have one.
    promote = await client.patch(
        f"/api/v1/users/{emeka['user_id']}", headers=bearer(d), json={"roles": ["class_teacher"]}
    )
    assert promote.status_code == 422

    # Reset: a new one-time password; the old one and the old session stop working.
    reset = await client.post(f"{P}/students/{emeka['user_id']}/password-reset", headers=bearer(d))
    assert reset.status_code == 200, reset.text
    fresh = reset.json()["temporary_password"]
    assert fresh != a["temporary_password"]
    assert (await client.get("/api/v1/auth/me", headers=bearer(me))).status_code == 401
    old = await client.post(SIGN_IN, json={**body, "password": a["temporary_password"]})
    assert old.status_code == 401
    assert (await client.post(SIGN_IN, json={**body, "password": fresh})).status_code == 200
    not_student = await client.post(
        f"{P}/students/{teacher['user_id']}/password-reset", headers=bearer(d)
    )
    assert not_student.json()["code"] == "not_a_student"

    # Adding an email later lets them sign in with it too.
    with_email = await client.patch(
        f"{P}/{emeka['user_id']}", headers=bearer(d), json={"email": "Emeka@People.ng"}
    )
    assert with_email.json()["email"] == "emeka@people.ng"
    by_email = await client.post(
        SIGN_IN, json={"school": "people", "email": "emeka@people.ng", "password": fresh}
    )
    assert by_email.status_code == 200, by_email.text

    # Old-system passwords work once, then are replaced with Argon2id.
    conn = await asyncpg.connect(owner_dsn)
    try:
        await conn.execute("SELECT set_config('app.rls_bypass', 'on', false)")
        await conn.execute(
            "UPDATE school_users SET password_hash = $1 WHERE email = $2", LEGACY, "s2@people.ng"
        )
        legacy = await client.post(
            SIGN_IN, json={"school": "people", "email": "s2@people.ng", "password": "Secret#123"}
        )
        assert legacy.status_code == 200, legacy.text
        stored = await conn.fetchval(
            "SELECT password_hash FROM school_users WHERE email = $1", "s2@people.ng"
        )
        assert stored.startswith("$argon2id$")
    finally:
        await conn.close()

    trail = await client.get("/api/v1/audit-events?limit=100", headers=bearer(d))
    actions = {e["action"] for e in trail.json()["items"]}
    assert {
        "people.student_added",
        "people.record_changed",
        "people.student_password_reset",
    } <= actions
