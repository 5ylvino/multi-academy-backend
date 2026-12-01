"""Demo and contact requests from the public website, and the owner console's inbox."""

from __future__ import annotations

from typing import Any

import asyncpg
import httpx
import pytest

from app.infrastructure.container import Container
from app.infrastructure.persistence.sqlalchemy.unit_of_work import SqlAlchemyUnitOfWorkFactory
from app.use_cases.enquiries.notifications import SendEnquiryEmails
from app.use_cases.shared.ports import EmailMessage
from tests.integration.conftest import Mailbox
from tests.integration.helpers import bearer, platform_session, register_and_verify

pytestmark = pytest.mark.integration

FORM: dict[str, Any] = {
    "kind": "demo",
    "name": "Adaeze Okafor",
    "email": "Adaeze@Greenfield.ng",
    "phone": "+234 803 555 0101",
    "organization": "Greenfield College, Enugu",
    "message": "We have 640 students across primary and secondary.\nCan you show us fees?",
    "website": "",
}


class _Outbox:
    def __init__(self) -> None:
        self.sent: list[EmailMessage] = []

    async def send(self, message: EmailMessage) -> None:
        self.sent.append(message)


def _uow(container: Container) -> SqlAlchemyUnitOfWorkFactory:
    return SqlAlchemyUnitOfWorkFactory(
        container.session_factory, console=container.console_session_factory
    )


async def test_demo_request_reaches_the_console_and_both_inboxes(
    client: httpx.AsyncClient, container: Container
) -> None:
    sent = await client.post("/api/v1/enquiries", json=FORM)
    assert sent.status_code == 201, sent.text
    reference = sent.json()["reference"]
    assert reference == "REQ-000001"

    owner = await platform_session(client, container, ["owner"])
    listing = await client.get("/api/v1/platform/enquiries", headers=bearer(owner))
    assert listing.status_code == 200, listing.text
    [item] = listing.json()["items"]
    assert item["reference"] == reference
    assert item["email"] == "adaeze@greenfield.ng"
    assert item["status"] == "new"
    assert item["message"].count("\n") == 1  # line breaks are kept

    # The worker sends a confirmation to the person and a heads-up to the sales inbox.
    box = _Outbox()
    await SendEnquiryEmails(
        email=box,
        uow_factory=_uow(container),
        sales_inbox="sales@mas.ng",
        console_app_url="https://console.mas.ng/",
    )({"enquiry_id": item["id"]})
    assert [m.to for m in box.sent] == ["sales@mas.ng", "adaeze@greenfield.ng"]
    assert f"https://console.mas.ng/enquiries/{item['id']}" in box.sent[0].text
    assert "Greenfield College" in box.sent[0].subject
    assert reference in box.sent[1].text
    # Without a sales inbox only the person hears back.
    box = _Outbox()
    await SendEnquiryEmails(
        email=box, uow_factory=_uow(container), sales_inbox=None, console_app_url="https://c"
    )({"enquiry_id": item["id"]})
    assert [m.to for m in box.sent] == ["adaeze@greenfield.ng"]

    counts = await client.get("/api/v1/platform/enquiries/counts", headers=bearer(owner))
    assert counts.json() == {"new": 1, "contacted": 0, "closed": 0}


async def test_sales_team_works_an_enquiry(client: httpx.AsyncClient, container: Container) -> None:
    await client.post("/api/v1/enquiries", json=FORM)
    await client.post(
        "/api/v1/enquiries",
        json={**FORM, "kind": "contact", "email": "bursar@hilltop.ng", "organization": "Hilltop"},
    )
    owner = await platform_session(client, container, ["owner"])
    demos = (
        await client.get(
            "/api/v1/platform/enquiries", headers=bearer(owner), params={"kind": "demo"}
        )
    ).json()["items"]
    assert [e["organization"] for e in demos] == ["Greenfield College, Enugu"]
    found = (
        await client.get("/api/v1/platform/enquiries", headers=bearer(owner), params={"q": "hill"})
    ).json()["items"]
    assert [e["kind"] for e in found] == ["contact"]
    enquiry_id = demos[0]["id"]

    contacted = await client.patch(
        f"/api/v1/platform/enquiries/{enquiry_id}",
        headers=bearer(owner),
        json={"status": "contacted", "note": "Call booked for Thursday 10am."},
    )
    assert contacted.status_code == 200, contacted.text
    assert contacted.json()["status"] == "contacted"
    assert contacted.json()["updated_by"] is not None

    # Once picked up, an enquiry never goes back to "new".
    back = await client.patch(
        f"/api/v1/platform/enquiries/{enquiry_id}", headers=bearer(owner), json={"status": "new"}
    )
    assert back.status_code == 409
    closed = await client.patch(
        f"/api/v1/platform/enquiries/{enquiry_id}", headers=bearer(owner), json={"status": "closed"}
    )
    assert closed.json()["note"] == "Call booked for Thursday 10am."
    reopened = await client.patch(
        f"/api/v1/platform/enquiries/{enquiry_id}",
        headers=bearer(owner),
        json={"status": "contacted"},
    )
    assert reopened.json()["status"] == "contacted"

    one = await client.get(f"/api/v1/platform/enquiries/{enquiry_id}", headers=bearer(owner))
    assert one.json()["status"] == "contacted"
    missing = await client.get(
        "/api/v1/platform/enquiries/0190f5b0-0000-7000-8000-000000000000", headers=bearer(owner)
    )
    assert missing.status_code == 404
    bad = await client.get(
        "/api/v1/platform/enquiries", headers=bearer(owner), params={"status": "won"}
    )
    assert bad.status_code == 422


async def test_auditor_reads_but_cannot_change(
    client: httpx.AsyncClient, container: Container
) -> None:
    await client.post("/api/v1/enquiries", json=FORM)
    auditor = await platform_session(client, container, ["auditor"])
    listing = await client.get("/api/v1/platform/enquiries", headers=bearer(auditor))
    assert listing.status_code == 200
    enquiry_id = listing.json()["items"][0]["id"]
    refused = await client.patch(
        f"/api/v1/platform/enquiries/{enquiry_id}",
        headers=bearer(auditor),
        json={"status": "closed"},
    )
    assert refused.status_code == 403


async def test_schools_never_see_enquiries(
    client: httpx.AsyncClient,
    container: Container,
    mailbox: Mailbox,
    app_dsn: str,
) -> None:
    await client.post("/api/v1/enquiries", json=FORM)
    school = await register_and_verify(
        client, container, mailbox, slug="nosy", email="head@nosy.ng"
    )
    refused = await client.get("/api/v1/platform/enquiries", headers=bearer(school))
    assert refused.status_code in (401, 403)

    # Row security: the school-facing database role can add an enquiry but read none, even when
    # something sets the bypass setting.
    conn = await asyncpg.connect(app_dsn)
    try:
        assert await conn.fetchval("SELECT count(*) FROM enquiries") == 0
        async with conn.transaction():
            await conn.execute("SELECT set_config('app.rls_bypass', 'on', true)")
            assert await conn.fetchval("SELECT count(*) FROM enquiries") == 0
            updated = await conn.execute("UPDATE enquiries SET status = 'closed'")
            assert updated == "UPDATE 0"
        with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError):
            await conn.execute("DELETE FROM enquiries")
    finally:
        await conn.close()


async def test_honeypot_and_validation(client: httpx.AsyncClient, container: Container) -> None:
    bot = await client.post("/api/v1/enquiries", json={**FORM, "website": "http://spam.example"})
    # A bot gets the same answer as a person, but nothing is kept.
    assert bot.status_code == 201
    assert bot.json()["reference"].startswith("REQ-")
    owner = await platform_session(client, container, ["owner"])
    listing = await client.get("/api/v1/platform/enquiries", headers=bearer(owner))
    assert listing.json()["items"] == []

    for bad, field in (
        ({"email": "not-an-email"}, "email"),
        ({"organization": "   "}, "organization"),
        ({"phone": "call me"}, "phone"),
    ):
        resp = await client.post("/api/v1/enquiries", json={**FORM, **bad})
        assert resp.status_code == 422, (bad, resp.text)
        assert field in resp.text
    unknown = await client.post("/api/v1/enquiries", json={**FORM, "kind": "sales"})
    assert unknown.status_code == 422


async def test_one_address_cannot_flood_the_form(
    client: httpx.AsyncClient, container: Container
) -> None:
    codes = [
        (
            await client.post("/api/v1/enquiries", json={**FORM, "email": f"p{n}@flood.ng"})
        ).status_code
        for n in range(6)
    ]
    assert codes == [201] * 5 + [429]
