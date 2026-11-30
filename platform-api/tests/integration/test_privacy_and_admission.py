"""Admission-number patterns, guardian consent (NDPA) and record retention."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import asyncpg
import httpx
import pytest

from app.infrastructure.container import Container
from tests.integration.conftest import Mailbox
from tests.integration.helpers import bearer
from tests.integration.test_finance_flows import _member, _school

pytestmark = pytest.mark.integration

P = "/api/v1/people"
PR = "/api/v1/privacy"


async def _add(client: httpx.AsyncClient, d: dict[str, Any], **extra: str) -> str:
    r = await client.post(
        f"{P}/students", headers=bearer(d), json={"full_name": "New Pupil", **extra}
    )
    assert r.status_code == 201, r.text
    return str(r.json()["student"]["admission_no"])


async def test_admission_number_pattern(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox
) -> None:
    sc = await _school(client, container, mailbox, "admit")
    d, teacher = sc["director"], sc["teacher"]
    year = (datetime.now(UTC).date() - timedelta(days=90)).year  # the session's start year
    url = f"{P}/admission-settings"

    assert (await client.get(url, headers=bearer(teacher))).status_code == 403
    first = (await client.get(url, headers=bearer(d))).json()
    assert first == {
        "prefix": "",
        "year": "full",
        "separator": "/",
        "digits": 4,
        "restart_yearly": True,
        "next_number": f"{year}/0001",
    }
    bad = await client.patch(url, headers=bearer(d), json={"year": "none"})
    assert bad.json()["code"] == "restart_needs_year"
    run_in = await client.patch(url, headers=bearer(d), json={"prefix": "ghs", "separator": ""})
    assert run_in.status_code == 422

    # A school moving over at number 500 continues from 501 in its own style.
    styled = await client.patch(
        url,
        headers=bearer(d),
        json={
            "prefix": "ghs",
            "year": "short",
            "separator": "-",
            "digits": 5,
            "next_sequence": 501,
        },
    )
    assert styled.status_code == 200, styled.text
    yy = f"{year % 100:02d}"
    assert styled.json()["next_number"] == f"GHS-{yy}-00501"
    assert await _add(client, d) == f"GHS-{yy}-00501"
    assert (await client.get(url, headers=bearer(d))).json()["next_number"] == f"GHS-{yy}-00502"

    # A running sequence with no year; numbers typed by hand are skipped, never reissued.
    running = await client.patch(
        url,
        headers=bearer(d),
        json={
            "year": "none",
            "restart_yearly": False,
            "separator": "",
            "digits": 3,
            "next_sequence": 7,
        },
    )
    assert running.json()["next_number"] == "GHS007"
    assert await _add(client, d) == "GHS007"
    assert await _add(client, d, admission_no="ghs008") == "GHS008"
    assert await _add(client, d) == "GHS009"

    log = await client.get(
        "/api/v1/audit-events",
        headers=bearer(d),
        params={"action": "people.admission_pattern_changed"},
    )
    assert log.status_code == 200, log.text
    assert len(log.json()["items"]) == 2


async def test_guardian_consent(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox
) -> None:
    sc = await _school(client, container, mailbox, "consent")
    d, ada, bola = sc["director"], sc["s1"], sc["s2"]
    parent = await _member(
        client,
        container,
        mailbox,
        d,
        slug="consent",
        email="parent@consent.ng",
        role="parent",
        name="Ngozi Obi",
    )
    linked = await client.post(
        f"/api/v1/users/{ada['user_id']}/guardians",
        headers=bearer(d),
        json={"parent_id": parent["user_id"], "relationship": "mother"},
    )
    assert linked.status_code == 201, linked.text
    ada_url = f"{PR}/students/{ada['user_id']}/consents"
    bola_url = f"{PR}/students/{bola['user_id']}/consents"

    # Ada sees that the tutor needs her parent's agreement; other students see nothing.
    own = (await client.get(ada_url, headers=bearer(ada))).json()
    assert own["purposes"] == [{"purpose": "ai_tutor", "required": True, "given": False}]
    assert (await client.get(ada_url, headers=bearer(bola))).status_code == 403
    assert (
        await client.post(ada_url, headers=bearer(ada), json={"purpose": "ai_tutor"})
    ).status_code == 403
    # Her parent agrees in the app; once is enough.
    given = await client.post(ada_url, headers=bearer(parent), json={"purpose": "ai_tutor"})
    assert given.status_code == 201, given.text
    assert (given.json()["method"], given.json()["active"]) == ("in_app", True)
    again = await client.post(ada_url, headers=bearer(parent), json={"purpose": "ai_tutor"})
    assert again.json()["code"] == "consent_exists"
    # A parent can't speak for someone else's child.
    assert (
        await client.post(bola_url, headers=bearer(parent), json={"purpose": "ai_tutor"})
    ).status_code == 403

    # The school records a signed form, saying where it is kept.
    no_note = await client.post(bola_url, headers=bearer(d), json={"purpose": "ai_tutor"})
    assert no_note.status_code == 422
    paper = await client.post(
        bola_url,
        headers=bearer(d),
        json={"purpose": "ai_tutor", "note": "Signed form in Bola's file, admin office"},
    )
    assert paper.json()["method"] == "paper"

    # An adult student decides for themselves.
    adult = await client.patch(
        f"{P}/{bola['user_id']}", headers=bearer(d), json={"date_of_birth": "2000-01-01"}
    )
    assert adult.status_code == 200, adult.text
    assert (await client.get(bola_url, headers=bearer(d))).json()["purposes"][0][
        "required"
    ] is False

    # Withdrawal is kept as history.
    withdrawn = await client.post(
        f"{ada_url}/ai_tutor/withdraw", headers=bearer(parent), json={"erase": True}
    )
    assert withdrawn.status_code == 200, withdrawn.text
    assert withdrawn.json()["consent"]["active"] is False
    assert withdrawn.json()["erased_sessions"] == 0
    assert (
        await client.post(f"{ada_url}/ai_tutor/withdraw", headers=bearer(parent), json={})
    ).status_code == 404
    history = (await client.get(ada_url, headers=bearer(parent))).json()
    assert history["purposes"][0]["given"] is False
    assert [h["withdrawn_by"] for h in history["history"]] == [parent["user_id"]]


async def test_retention_settings_and_purge(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox, owner_dsn: str
) -> None:
    sc = await _school(client, container, mailbox, "retain")
    d, ada = sc["director"], sc["s1"]
    url = f"{PR}/retention"

    assert (await client.get(url, headers=bearer(sc["teacher"]))).status_code == 403
    assert (await client.get(url, headers=bearer(d))).json() == {
        "tutor_conversation_days": 365,
        "read_notification_days": 180,
    }
    too_short = await client.patch(url, headers=bearer(d), json={"tutor_conversation_days": 10})
    assert too_short.status_code == 422
    changed = await client.patch(url, headers=bearer(d), json={"read_notification_days": 30})
    assert changed.json() == {"tutor_conversation_days": 365, "read_notification_days": 30}

    conn = await asyncpg.connect(owner_dsn)
    try:
        tenant = await conn.fetchval(
            "SELECT tenant_id FROM school_users WHERE id = $1", ada["user_id"]
        )
        await conn.execute("SET app.rls_bypass = 'on'")
        for title, read_days_ago in (("old", 40), ("recent", 10), ("unread", None)):
            await conn.execute(
                "INSERT INTO communication_notifications (tenant_id, id, user_id, kind, title, "
                "body, created_at, read_at) VALUES ($1, gen_random_uuid(), $2, 'general', $3, "
                "'x', now() - interval '60 days', "
                "CASE WHEN $4::int IS NULL THEN NULL ELSE now() - make_interval(days => $4) END)",
                tenant,
                ada["user_id"],
                title,
                read_days_ago,
            )
        for topic, days_ago in (("Old topic", 400), ("New topic", 5)):
            sid = await conn.fetchval(
                "INSERT INTO tutor_sessions (tenant_id, id, learner_id, started_by, grade, "
                "subject, topic, grade_level, mode, status, started_at, last_turn_at) VALUES "
                "($1, gen_random_uuid(), $2, $2, 'Primary 3', 'Mathematics', $3, 'p3', "
                "'explain', 'ended', now() - make_interval(days => $4), "
                "now() - make_interval(days => $4)) RETURNING id",
                tenant,
                ada["user_id"],
                topic,
                days_ago,
            )
            await conn.execute(
                "INSERT INTO tutor_turns (tenant_id, session_id, seq, speaker, text, created_at) "
                "VALUES ($1, $2, 1, 'learner', 'hello', now())",
                tenant,
                sid,
            )

        sessions, notices = await container.use_cases.retention.purge()
        assert (sessions, notices) == (1, 1)
        left = await conn.fetch(
            "SELECT title FROM communication_notifications WHERE tenant_id = $1 ORDER BY title",
            tenant,
        )
        assert [r["title"] for r in left] == ["recent", "unread"]
        topics = await conn.fetch("SELECT topic FROM tutor_sessions WHERE tenant_id = $1", tenant)
        assert [r["topic"] for r in topics] == ["New topic"]
        assert (
            await conn.fetchval("SELECT count(*) FROM tutor_turns WHERE tenant_id = $1", tenant)
            == 1
        )
    finally:
        await conn.close()
