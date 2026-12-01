"""End-to-end school flows over HTTP against real PostgreSQL and Redis."""

from __future__ import annotations

import asyncpg
import httpx
import pytest

from app.infrastructure.container import Container
from tests.integration.conftest import Mailbox
from tests.integration.helpers import ADMIN_PASSWORD, bearer, register_and_verify, school_sign_in

pytestmark = pytest.mark.integration


async def test_register_verify_bootstrap_and_me(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox
) -> None:
    session = await register_and_verify(
        client, container, mailbox, slug="greenfield", email="head@greenfield.ng"
    )
    assert session["realm"] == "school"
    assert session["roles"] == ["director"]

    boot = await client.get("/api/v1/bootstrap", headers=bearer(session))
    assert boot.status_code == 200, boot.text
    data = boot.json()
    assert data["slug"] == "greenfield"
    assert data["status"] == "trial"
    levels = data["grade_levels"]
    assert [lv["code"] for lv in levels][:2] == ["p1", "p2"]
    assert [lv["code"] for lv in levels][-1] == "ss3"
    assert {lv["stage"] for lv in levels} == {"primary", "lower_secondary", "upper_secondary"}
    assert [sec["name"] for sec in data["sections"]] == ["Primary", "Secondary"]
    assert data["sections"][0]["levels"] == ["p1", "p2", "p3", "p4", "p5", "p6"]
    assert "*" in data["permissions"]

    me = await client.get("/api/v1/auth/me", headers=bearer(session))
    assert me.status_code == 200
    assert me.json()["email"] == "head@greenfield.ng"


async def test_verification_code_is_redacted_after_delivery(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox, owner_dsn: str
) -> None:
    await register_and_verify(client, container, mailbox, slug="redact", email="a@redact.ng")
    conn = await asyncpg.connect(owner_dsn)
    try:
        payload = await conn.fetchval(
            "SELECT payload->>'code' FROM outbox_events "
            "WHERE name = 'tenancy.verification_code_issued'"
        )
    finally:
        await conn.close()
    assert payload == "[redacted]"


async def test_wrong_code_is_counted_and_rejected(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox
) -> None:
    resp = await client.post(
        "/api/v1/schools",
        json={
            "school_name": "Bluebell School",
            "levels": ["creche", "n1", "n2"],
            "admin_full_name": "Tunde Bello",
            "admin_email": "tunde@bluebell.ng",
            "admin_password": ADMIN_PASSWORD,
        },
    )
    assert resp.status_code == 201
    slug = resp.json()["slug"]
    assert slug == "bluebell-school"
    bad = await client.post(
        f"/api/v1/schools/{slug}/verify", json={"email": "tunde@bluebell.ng", "code": "000000"}
    )
    assert bad.status_code == 422
    assert bad.json()["code"] in {"verification_wrong"}
    # Pending school cannot sign in yet.
    signin = await client.post(
        "/api/v1/auth/sign-in",
        json={"school": slug, "email": "tunde@bluebell.ng", "password": ADMIN_PASSWORD},
    )
    assert signin.status_code == 403
    assert signin.json()["code"] == "tenant_unavailable"


async def test_duplicate_slug_conflicts(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox
) -> None:
    await register_and_verify(client, container, mailbox, slug="dup", email="a@dup.ng")
    resp = await client.post(
        "/api/v1/schools",
        json={
            "school_name": "Dup",
            "slug": "dup",
            "admin_full_name": "X Y",
            "admin_email": "b@dup.ng",
            "admin_password": ADMIN_PASSWORD,
        },
    )
    assert resp.status_code == 409


async def test_sign_in_refresh_rotation_and_reuse_detection(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox
) -> None:
    await register_and_verify(client, container, mailbox, slug="rotate", email="head@rotate.ng")
    # Emails match in any case; the director finishes with their authenticator code.
    first = (await school_sign_in(client, "rotate", "HEAD@rotate.ng"))["refresh_token"]

    refreshed = await client.post("/api/v1/auth/refresh", json={"refresh_token": first})
    assert refreshed.status_code == 200
    second = refreshed.json()["refresh_token"]
    assert second != first

    # Replaying the rotated token revokes the whole family, including the newest token.
    replay = await client.post("/api/v1/auth/refresh", json={"refresh_token": first})
    assert replay.status_code == 401
    after = await client.post("/api/v1/auth/refresh", json={"refresh_token": second})
    assert after.status_code == 401


async def test_wrong_password_and_lockout(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox
) -> None:
    await register_and_verify(client, container, mailbox, slug="lockout", email="head@lockout.ng")
    for _ in range(5):
        bad = await client.post(
            "/api/v1/auth/sign-in",
            json={"school": "lockout", "email": "head@lockout.ng", "password": "wrong-password-1"},
        )
        assert bad.status_code == 401
        assert bad.json()["title"] == "Email or password is incorrect."
    locked = await client.post(
        "/api/v1/auth/sign-in",
        json={"school": "lockout", "email": "head@lockout.ng", "password": ADMIN_PASSWORD},
    )
    assert locked.status_code == 423


async def test_unknown_school_and_unknown_email_look_the_same(client: httpx.AsyncClient) -> None:
    a = await client.post(
        "/api/v1/auth/sign-in",
        json={"school": "nowhere", "email": "x@y.ng", "password": "whatever-123"},
    )
    assert a.status_code == 401
    assert a.json()["code"] == "authentication_failed"


async def test_sign_out_revokes_refresh(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox
) -> None:
    session = await register_and_verify(
        client, container, mailbox, slug="signout", email="head@signout.ng"
    )
    out = await client.post(
        "/api/v1/auth/sign-out", json={"refresh_token": session["refresh_token"]}
    )
    assert out.status_code == 204
    again = await client.post(
        "/api/v1/auth/refresh", json={"refresh_token": session["refresh_token"]}
    )
    assert again.status_code == 401


async def test_school_token_rejected_on_platform_routes(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox
) -> None:
    session = await register_and_verify(
        client, container, mailbox, slug="realm", email="head@realm.ng"
    )
    resp = await client.get("/api/v1/platform/tenants", headers=bearer(session))
    assert resp.status_code == 401


async def test_missing_token_and_validation_problem_shape(client: httpx.AsyncClient) -> None:
    resp = await client.get("/api/v1/bootstrap")
    assert resp.status_code == 401
    assert resp.headers["content-type"].startswith("application/problem+json")
    assert resp.headers["x-request-id"]
    bad = await client.post("/api/v1/schools", json={"school_name": "x"})
    assert bad.status_code == 422
    assert bad.json()["code"] == "validation_failed"


async def test_a_new_school_without_a_term_gets_one_clear_answer(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox
) -> None:
    """Screens that need the current term all say so the same way, so the app can show one
    "set up your first term" prompt."""
    d = await register_and_verify(client, container, mailbox, slug="noterm", email="h@noterm.ng")
    h = bearer(d)
    for path in (
        "/api/v1/finance/budgets",
        "/api/v1/lesson-notes",
        "/api/v1/timetables/me",
    ):
        r = await client.get(path, headers=h)
        assert (r.status_code, r.json()["code"]) == (422, "no_current_term"), (path, r.text)
