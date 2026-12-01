"""Consent slips end to end: drafting, sending, parents' answers, reminders and closing."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app.infrastructure.container import Container
from tests.integration.conftest import Mailbox
from tests.integration.helpers import bearer
from tests.integration.test_clinic_and_gate import _notices
from tests.integration.test_finance_flows import _today
from tests.integration.test_gradebook import _gradebook_school
from tests.integration.test_payment_proofs_flows import _parent

pytestmark = pytest.mark.integration

CON = "/api/v1/consent"


async def test_consent_slip_round_trip(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox
) -> None:
    sc = await _gradebook_school(client, container, mailbox, "consent")
    parent = await _parent(client, container, mailbox, sc, "consent")
    principal, teacher, maths = sc["principal"], sc["teacher"], sc["maths"]
    p3, jss1 = sc["classes"]["P3"], sc["classes"]["JSS1"]
    ada, bola = sc["s1"]["user_id"], sc["s2"]["user_id"]
    body = {
        "title": "Trip to the National Museum",
        "details": "We leave at 8:00 and return by 14:00. Bring a packed lunch.",
        "kind": "trip",
        "class_ids": [p3],
        "respond_by": (datetime.now(UTC) + timedelta(days=2)).isoformat(),
        "event_on": str(_today() + timedelta(days=5)),
    }

    # Drafting: leaders only, one level per slip, a reply-by time ahead.
    assert (
        await client.post(f"{CON}/slips", headers=bearer(teacher), json=body)
    ).status_code == 403
    mixed = await client.post(
        f"{CON}/slips", headers=bearer(principal), json={**body, "class_ids": [p3, jss1]}
    )
    assert mixed.status_code == 422
    past = {**body, "respond_by": (datetime.now(UTC) - timedelta(hours=1)).isoformat()}
    assert (
        await client.post(f"{CON}/slips", headers=bearer(principal), json=past)
    ).status_code == 422
    made = await client.post(f"{CON}/slips", headers=bearer(principal), json=body)
    assert made.status_code == 201, made.text
    slip = made.json()["id"]
    assert made.json()["status"] == "draft"
    edited = await client.put(
        f"{CON}/slips/{slip}", headers=bearer(principal), json={**body, "kind": "event"}
    )
    assert edited.json()["kind"] == "event", edited.text

    # Sending fixes who it asks about and tells the parents.
    sent = await client.post(f"{CON}/slips/{slip}/send", headers=bearer(principal))
    assert sent.status_code == 200, sent.text
    assert (sent.json()["status"], sent.json()["pending"]) == ("open", 2)
    late_edit = await client.put(f"{CON}/slips/{slip}", headers=bearer(principal), json=body)
    assert late_edit.json()["code"] == "slip_sent"
    notice = (await _notices(client, parent))[0]
    assert notice["title"] == "Consent needed: Trip to the National Museum"
    assert notice["body"].startswith("For ")

    # Parents answer for their own child and may change their mind; students only look.
    mine = (await client.get(f"{CON}/mine", headers=bearer(parent))).json()
    assert [(m["student_name"], m["answer"], m["can_answer"]) for m in mine] == [
        ("Ada Obi", "pending", True)
    ]
    not_mine = await client.post(
        f"{CON}/slips/{slip}/answer",
        headers=bearer(parent),
        json={"student_id": bola, "agree": True},
    )
    assert not_mine.status_code == 403
    yes = await client.post(
        f"{CON}/slips/{slip}/answer",
        headers=bearer(parent),
        json={"student_id": ada, "agree": True, "note": "Inhaler packed."},
    )
    assert (yes.json()["answer"], yes.json()["note"]) == ("given", "Inhaler packed."), yes.text
    no = await client.post(
        f"{CON}/slips/{slip}/answer",
        headers=bearer(parent),
        json={"student_id": ada, "agree": False},
    )
    assert no.json()["answer"] == "declined"
    own = (await client.get(f"{CON}/mine", headers=bearer(sc["s1"]))).json()
    assert [(m["answer"], m["can_answer"]) for m in own] == [("declined", False)]
    assert (
        await client.post(
            f"{CON}/slips/{slip}/answer",
            headers=bearer(sc["s1"]),
            json={"student_id": ada, "agree": True},
        )
    ).status_code == 403

    # The class teacher sees the class list; a subject teacher doesn't.
    seen = await client.get(f"{CON}/slips/{slip}", headers=bearer(teacher))
    assert seen.status_code == 200, seen.text
    assert [(r["student_name"], r["answer"]) for r in seen.json()["replies"]] == [
        ("Ada Obi", "declined"),
        ("Bola Ade", "pending"),
    ]
    assert seen.json()["replies"][0]["answered_by_name"] == "Ngozi Obi"
    assert (await client.get(f"{CON}/slips/{slip}", headers=bearer(maths))).status_code == 403

    # Reminders at most once a day; closing stops answers.
    reminded = await client.post(f"{CON}/slips/{slip}/remind", headers=bearer(principal))
    assert (reminded.json()["declined"], reminded.json()["pending"]) == (1, 1), reminded.text
    again = await client.post(f"{CON}/slips/{slip}/remind", headers=bearer(principal))
    assert again.json()["code"] == "reminded_recently"
    closed = await client.post(f"{CON}/slips/{slip}/close", headers=bearer(principal))
    assert (closed.json()["status"], closed.json()["accepting"]) == ("closed", False)
    shut = await client.post(
        f"{CON}/slips/{slip}/answer",
        headers=bearer(parent),
        json={"student_id": ada, "agree": True},
    )
    assert shut.json()["code"] == "slip_not_open"

    # A draft can be cancelled; the list shows the tallies.
    draft = (await client.post(f"{CON}/slips", headers=bearer(principal), json=body)).json()
    gone = await client.post(f"{CON}/slips/{draft['id']}/cancel", headers=bearer(principal))
    assert gone.json()["status"] == "cancelled"
    listed = await client.get(
        f"{CON}/slips", headers=bearer(principal), params={"status": "closed"}
    )
    assert [(s["id"], s["declined"], s["pending"]) for s in listed.json()["items"]] == [
        (slip, 1, 1)
    ]
    log = await client.get(
        "/api/v1/audit-events", headers=bearer(sc["director"]), params={"action": "consent."}
    )
    answers = [e for e in log.json()["items"] if e["action"] == "consent.answered"]
    assert [a["details"]["previous"] for a in answers] == ["given", "pending"]
