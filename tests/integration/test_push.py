"""Push notifications to the mobile app, end to end: registration, sending, sign-out, receipts."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import asyncpg
import httpx
import pytest

from app.infrastructure.clock import SystemClock
from app.infrastructure.container import Container
from app.infrastructure.messaging.outbox_relay import OutboxRelay
from app.infrastructure.persistence.sqlalchemy.unit_of_work import SqlAlchemyUnitOfWorkFactory
from app.use_cases.communication.push import (
    PushMaintenance,
    SendAnnouncementPush,
    SendNotificationPushes,
)
from tests.fakes.push import FakePushSender
from tests.integration.conftest import Mailbox
from tests.integration.helpers import bearer
from tests.integration.test_communication import _setup

pytestmark = pytest.mark.integration

DEVICES = "/api/v1/me/push-devices"


def _token(name: str) -> str:
    return f"ExponentPushToken[{name:_<22}]"


def _wire(container: Container, fake: FakePushSender) -> PushMaintenance:
    uow = SqlAlchemyUnitOfWorkFactory(
        container.session_factory, console=container.console_session_factory
    )
    clock = SystemClock()
    container.outbox = OutboxRelay(
        container.session_factory,
        {
            "communication.notified": [
                SendNotificationPushes(sender=fake, uow_factory=uow, clock=clock)
            ],
            "communication.announcement_live": [
                SendAnnouncementPush(sender=fake, uow_factory=uow, clock=clock)
            ],
        },
    )
    return PushMaintenance(sender=fake, uow_factory=uow, clock=clock)


async def _register(
    client: httpx.AsyncClient, who: dict[str, Any], token: str, platform: str = "android"
) -> str:
    r = await client.put(
        DEVICES,
        headers=bearer(who),
        json={"token": token, "platform": platform, "app_version": "1.0.0", "locale": "en"},
    )
    assert r.status_code == 200, r.text
    return str(r.json()["id"])


async def _drain(container: Container) -> None:
    while await container.outbox.run_once():
        pass


async def test_phones_get_notices_and_announcements_while_signed_in(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox, owner_dsn: str
) -> None:
    sc = await _setup(client, container, mailbox, "pushy")
    director, teacher, parent = sc["director"], sc["teacher"], sc["parent"]
    await container.outbox.run_once()
    fake = FakePushSender()
    sweeps = _wire(container, fake)

    # Registration.
    bad = await client.put(
        DEVICES, headers=bearer(parent), json={"token": "not-a-token-at-all-xx", "platform": "ios"}
    )
    assert bad.status_code == 422
    assert bad.json()["code"] == "push_token_invalid"
    parent_phone = await _register(client, parent, _token("parent"), "ios")
    assert await _register(client, parent, _token("parent"), "ios") == parent_phone
    teacher_phone = await _register(client, teacher, _token("teacher"))
    await _register(client, sc["s1"], _token("s1"))
    await _register(client, director, _token("director"))
    anonymous = await client.put(DEVICES, json={"token": _token("x"), "platform": "ios"})
    assert anonymous.status_code == 401

    # A message notice reaches the teacher's phone without what the parent wrote.
    started = await client.post(
        "/api/v1/conversations",
        headers=bearer(parent),
        json={
            "subject": "Ada's reading",
            "participant_ids": [teacher["user_id"]],
            "student_id": sc["s1"]["user_id"],
            "body": "Ada has been unwell all week.",
        },
    )
    assert started.status_code == 201, started.text
    await _drain(container)
    assert [m.to for m in fake.sent] == [_token("teacher")]
    sent = fake.sent[0]
    assert "unwell" not in sent.content.body
    assert sent.content.link_type == "conversation"
    assert sent.badge == 1

    # An announcement goes to its audience's phones once it is live, not to its author.
    fake.sent.clear()
    later = (datetime.now(UTC) + timedelta(hours=3)).isoformat()
    for body in (
        {"title": "Sports day", "body": "Friday.", "roles": ["parent", "student"]},
        {"title": "Next week", "body": "Soon.", "roles": ["parent"], "publish_at": later},
    ):
        r = await client.post("/api/v1/announcements", headers=bearer(director), json=body)
        assert r.status_code == 201, r.text
    assert await sweeps.queue_due_announcements() == 1
    assert await sweeps.queue_due_announcements() == 0  # once only
    await _drain(container)
    assert sorted(m.to for m in fake.sent) == [_token("parent"), _token("s1")]
    assert {m.content.body for m in fake.sent} == {"Sports day"}
    assert all(m.content.title == "Pushy Academy" for m in fake.sent)

    # After signing out, the parent's phone gets nothing even though it never unregistered.
    fake.sent.clear()
    out = await client.post(
        "/api/v1/auth/sign-out", json={"refresh_token": parent["refresh_token"]}
    )
    assert out.status_code == 204
    r = await client.post(
        f"/api/v1/conversations/{started.json()['conversation']['id']}/messages",
        headers=bearer(teacher),
        json={"body": "She can rest at home."},
    )
    assert r.status_code == 201, r.text
    await _drain(container)
    assert fake.sent == []

    # Removing a phone: only its owner can, and only once.
    assert (
        await client.delete(f"{DEVICES}/{teacher_phone}", headers=bearer(director))
    ).status_code == 404
    assert (
        await client.delete(f"{DEVICES}/{teacher_phone}", headers=bearer(teacher))
    ).status_code == 204
    assert (
        await client.delete(f"{DEVICES}/{teacher_phone}", headers=bearer(teacher))
    ).status_code == 404

    # Receipts: a phone Expo later reports gone is dropped; checked tickets are cleared.
    fake.gone_later.add(_token("s1"))
    conn = await asyncpg.connect(owner_dsn)
    try:
        await conn.execute(
            "UPDATE communication_push_tickets SET created_at = now() - interval '20 minutes'"
        )
        report = await sweeps.check_receipts()
        assert report.checked == 2  # the teacher's ticket went with the teacher's phone
        assert report.dropped_devices == 1
        left = await conn.fetch("SELECT token FROM communication_push_devices ORDER BY token")
        assert [r["token"] for r in left] == [_token("director"), _token("parent")]
        assert await conn.fetchval("SELECT count(*) FROM communication_push_tickets") == 0
    finally:
        await conn.close()


async def test_old_and_withdrawn_announcements_are_not_pushed(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox, owner_dsn: str
) -> None:
    sc = await _setup(client, container, mailbox, "quiet")
    fake = FakePushSender()
    sweeps = _wire(container, fake)
    await _register(client, sc["parent"], _token("parent"))
    ids = []
    for title in ("Old news", "Withdrawn", "Fresh"):
        r = await client.post(
            "/api/v1/announcements",
            headers=bearer(sc["director"]),
            json={"title": title, "body": "Details.", "roles": ["parent"]},
        )
        assert r.status_code == 201, r.text
        ids.append(r.json()["id"])
    withdrawn = await client.post(
        f"/api/v1/announcements/{ids[1]}/withdraw",
        headers=bearer(sc["director"]),
        json={"reason": "Sent by mistake"},
    )
    assert withdrawn.status_code == 200, withdrawn.text
    conn = await asyncpg.connect(owner_dsn)
    try:
        await conn.execute(
            "UPDATE communication_announcements SET publish_at = now() - interval '2 days', "
            "created_at = now() - interval '2 days' WHERE id = $1",
            ids[0],
        )
    finally:
        await conn.close()
    assert await sweeps.queue_due_announcements() == 1
    await _drain(container)
    assert [m.content.body for m in fake.sent] == ["Fresh"]
