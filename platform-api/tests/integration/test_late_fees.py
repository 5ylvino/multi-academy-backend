"""Late fees: off by default, flat or percentage, grace days, charged once, waived by voiding."""

from __future__ import annotations

import asyncio
from datetime import timedelta

import asyncpg
import httpx
import pytest

from app.infrastructure.container import Container
from tests.integration.conftest import Mailbox
from tests.integration.helpers import bearer
from tests.integration.test_finance_flows import FIN, _balanced, _fee, _key, _school, _today

pytestmark = pytest.mark.integration

RULES = f"{FIN}/late-fee-rules"
RUN = f"{FIN}/late-fees/run"


async def _backdate(owner_dsn: str, invoice_ids: list[str], days: int) -> None:
    """Invoices can't be issued in the past, so move their due date back directly."""
    conn = await asyncpg.connect(owner_dsn)
    try:
        async with conn.transaction():
            await conn.execute("SET LOCAL app.rls_bypass = 'on'")
            await conn.execute(
                "UPDATE finance_invoices SET due_on = $1 WHERE id = ANY($2::uuid[])",
                _today() - timedelta(days=days),
                invoice_ids,
            )
    finally:
        await conn.close()


async def test_late_fees_end_to_end(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox, owner_dsn: str
) -> None:
    sc = await _school(client, container, mailbox, "latefees")
    b, teacher = sc["bursar"], sc["teacher"]
    await _fee(client, b, name="Tuition", amount_minor=10_000_000)
    run = await client.post(
        f"{FIN}/billing-runs", headers=bearer(b), json={"due_on": str(_today())}
    )
    assert run.json()["invoiced"] == 3, run.text
    term = {
        i["student_id"]: i
        for i in (await client.get(f"{FIN}/invoices", headers=bearer(b))).json()["items"]
    }

    # Off by default, with sensible defaults ready to switch on.
    rules = await client.get(RULES, headers=bearer(b))
    assert rules.status_code == 200, rules.text
    assert rules.json() == {
        "enabled": False,
        "kind": "percent",
        "flat_minor": 0,
        "percent_bp": 500,
        "grace_days": 7,
        "cap_minor": None,
        "currency": "NGN",
        "summary": "Late fees are off",
    }
    off = await client.post(RUN, headers=bearer(b))
    assert off.status_code == 409
    assert off.json()["code"] == "late_fees_off"
    assert (
        await client.patch(RULES, headers=bearer(teacher), json={"enabled": True})
    ).status_code == 403
    assert (await client.post(RUN, headers=bearer(teacher))).status_code == 403
    flat_without_amount = await client.patch(
        RULES, headers=bearer(b), json={"enabled": True, "kind": "flat"}
    )
    assert flat_without_amount.status_code == 422
    assert flat_without_amount.json()["code"] == "late_fee_amount_needed"
    assert (
        await client.patch(RULES, headers=bearer(b), json={"percent_bp": 3000})
    ).status_code == 422

    # On, 5% after 7 days: fees due today aren't late yet.
    on = await client.patch(RULES, headers=bearer(b), json={"enabled": True})
    assert on.status_code == 200, on.text
    assert on.json()["summary"].startswith("5% of the overdue amount")
    first = await client.post(RUN, headers=bearer(b))
    assert first.status_code == 200, first.text
    assert first.json()["charged"] == 0

    # Ten days overdue: still inside a 14-day grace period.
    await _backdate(owner_dsn, [i["id"] for i in term.values()], days=10)
    longer = await client.patch(RULES, headers=bearer(b), json={"grace_days": 14})
    assert longer.json()["grace_days"] == 14
    assert (await client.post(RUN, headers=bearer(b))).json()["charged"] == 0

    # Seven days' grace and a cap: the two unpaid invoices get 5% capped at NGN 3,000; the
    # paid one none.
    paid = await client.post(
        f"{FIN}/payments",
        headers={**bearer(b), **_key(71)},
        json={"student_id": sc["s3"]["user_id"], "amount_minor": 10_000_000, "method": "cash"},
    )
    assert paid.status_code == 201, paid.text
    capped = await client.patch(
        RULES, headers=bearer(b), json={"grace_days": 7, "cap_minor": 300_000}
    )
    assert capped.json()["cap_minor"] == 300_000
    charged = await client.post(RUN, headers=bearer(b))
    assert charged.json() == {"charged": 2, "total": {"amount_minor": 600_000, "currency": "NGN"}}
    again = await client.post(RUN, headers=bearer(b))
    assert again.json()["charged"] == 0  # once per invoice

    fees = [
        i
        for i in (await client.get(f"{FIN}/invoices", headers=bearer(b))).json()["items"]
        if i["kind"] == "late_fee"
    ]
    assert len(fees) == 2
    ada_fee = next(f for f in fees if f["student_id"] == sc["s1"]["user_id"])
    assert ada_fee["late_fee_for"] == term[sc["s1"]["user_id"]]["id"]
    assert ada_fee["total"]["amount_minor"] == 300_000
    assert ada_fee["due_on"] == str(_today())
    assert ada_fee["lines"][0]["description"] == (
        f"Late fee on invoice {term[sc['s1']['user_id']]['number']}"
    )
    assert term[sc["s1"]["user_id"]]["late_fee_for"] is None
    accounts = await _balanced(client, b)
    assert accounts["late_fee_income"] == -600_000

    # The student is told.
    notices = await client.get("/api/v1/notifications", headers=bearer(sc["s1"]))
    assert any(n["title"].startswith("Late fee added") for n in notices.json()["items"]), (
        notices.text
    )

    # Waiving is voiding the fee, and a waived fee is never charged again.
    waived = await client.post(
        f"{FIN}/invoices/{ada_fee['id']}/void",
        headers=bearer(b),
        json={"reason": "Parent agreed a payment date"},
    )
    assert waived.status_code == 200, waived.text
    assert (await client.post(RUN, headers=bearer(b))).json()["charged"] == 0
    assert (await _balanced(client, b))["late_fee_income"] == -300_000

    # The hourly worker charges a flat fee on a new overdue invoice; late fees take none.
    flat = await client.patch(
        RULES, headers=bearer(b), json={"kind": "flat", "flat_minor": 250_000, "clear_cap": True}
    )
    assert flat.status_code == 200, flat.text
    assert flat.json()["cap_minor"] is None
    assert flat.json()["summary"].startswith("NGN 2,500.00, charged once")
    item = await _fee(client, b, name="Excursion", amount_minor=1_000_000)
    adhoc = await client.post(
        f"{FIN}/invoices",
        headers=bearer(b),
        json={
            "student_id": sc["s2"]["user_id"],
            "fee_item_ids": [item["id"]],
            "due_on": str(_today()),
        },
    )
    assert adhoc.status_code == 201, adhoc.text
    assert await container.use_cases.late_fees.run() == 0  # due today: not late yet
    await _backdate(owner_dsn, [adhoc.json()["id"]], days=8)
    # Two workers at once still charge it once.
    both = await asyncio.gather(
        container.use_cases.late_fees.run(), container.use_cases.late_fees.run()
    )
    assert sorted(both) == [0, 1]
    assert await container.use_cases.late_fees.run() == 0
    newest = [
        i
        for i in (await client.get(f"{FIN}/invoices", headers=bearer(b))).json()["items"]
        if i["late_fee_for"] == adhoc.json()["id"]
    ]
    assert [i["total"]["amount_minor"] for i in newest] == [250_000]

    # Turning it off stops charging; the audit trail has both kinds of entry.
    assert (
        await client.patch(RULES, headers=bearer(b), json={"enabled": False})
    ).status_code == 200
    assert await container.use_cases.late_fees.run() == 0
    trail = await client.get(
        "/api/v1/audit-events", headers=bearer(sc["director"]), params={"limit": 100}
    )
    assert trail.status_code == 200, trail.text
    actions = [e["action"] for e in trail.json()["items"]]
    assert actions.count("finance.late_fee_charged") == 3
    assert "finance.late_fee_rules_changed" in actions
