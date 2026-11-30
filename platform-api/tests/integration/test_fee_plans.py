"""Instalment plans, family and staff-child discounts, and balances brought forward."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from app.infrastructure.container import Container
from tests.integration.conftest import Mailbox
from tests.integration.helpers import bearer
from tests.integration.test_finance_flows import (
    FIN,
    _balanced,
    _fee,
    _key,
    _member,
    _school,
    _today,
)

pytestmark = pytest.mark.integration


async def _guardian(
    client: httpx.AsyncClient, sc: dict[str, Any], adult: dict[str, Any], child: str
) -> None:
    r = await client.post(
        f"/api/v1/users/{sc[child]['user_id']}/guardians",
        headers=bearer(sc["director"]),
        json={"parent_id": adult["user_id"], "relationship": "guardian"},
    )
    assert r.status_code == 201, r.text


async def test_plans_discounts_and_balance_forward(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox
) -> None:
    sc = await _school(client, container, mailbox, "feeplans")
    b, d, teacher = sc["bursar"], sc["director"], sc["teacher"]
    parent = await _member(
        client,
        container,
        mailbox,
        d,
        slug="feeplans",
        email="parent@feeplans.ng",
        role="parent",
        name="Ngozi Obi",
    )
    staff = await _member(
        client,
        container,
        mailbox,
        d,
        slug="feeplans",
        email="staff@feeplans.ng",
        role="parent",
        name="Kemi Bello",
    )
    # Ada and Bola share a parent; Chidi is the child of a parent who also works here.
    await _guardian(client, sc, parent, "s1")
    await _guardian(client, sc, parent, "s2")
    await _guardian(client, sc, staff, "s3")
    promoted = await client.patch(
        f"/api/v1/users/{staff['user_id']}",
        headers=bearer(d),
        json={"roles": ["parent", "bursar"]},
    )
    assert promoted.status_code == 200, promoted.text
    await _fee(client, b, name="Tuition", amount_minor=10_000_000)

    # Plans: parts add to 100% and fall due in order.
    url = f"{FIN}/instalment-plans"
    half = {"name": "Bad", "parts": [{"share_bp": 5000, "days_after_start": 0}] * 2}
    assert (await client.post(url, headers=bearer(b), json=half)).json()["code"] == (
        "parts_out_of_order"
    )
    short = {
        "name": "Bad",
        "parts": [
            {"share_bp": 5000, "days_after_start": 0},
            {"share_bp": 4000, "days_after_start": 30},
        ],
    }
    assert (await client.post(url, headers=bearer(b), json=short)).json()["code"] == (
        "shares_not_100"
    )
    sixty_forty = {
        "name": "60/40 by mid-term",
        "parts": [
            {"share_bp": 6000, "days_after_start": 0},
            {"share_bp": 4000, "days_after_start": 45},
        ],
    }
    assert (await client.post(url, headers=bearer(teacher), json=sixty_forty)).status_code == 403
    plan = await client.post(url, headers=bearer(b), json=sixty_forty)
    assert plan.status_code == 201, plan.text
    dup = await client.post(url, headers=bearer(b), json=sixty_forty)
    assert dup.json()["code"] == "plan_name_taken"

    # Family rules: 10% for a second child, 25% for a staff member's child.
    rules = await client.patch(
        f"{FIN}/discount-rules",
        headers=bearer(b),
        json={"second_child_bp": 1000, "third_child_bp": 2000, "staff_child_bp": 2500},
    )
    assert rules.status_code == 200, rules.text
    assert (
        await client.patch(
            f"{FIN}/discount-rules", headers=bearer(b), json={"staff_child_bp": 6000}
        )
    ).status_code == 422

    run = await client.post(
        f"{FIN}/billing-runs", headers=bearer(b), json={"instalment_plan_id": plan.json()["id"]}
    )
    assert run.json()["invoiced"] == 3, run.text
    invoices = {
        i["student_id"]: i
        for i in (await client.get(f"{FIN}/invoices", headers=bearer(b))).json()["items"]
    }
    ada, bola, chidi = (invoices[sc[k]["user_id"]] for k in ("s1", "s2", "s3"))
    siblings = sorted([ada, bola], key=lambda i: i["total"]["amount_minor"])
    assert [i["total"]["amount_minor"] for i in siblings] == [9_000_000, 10_000_000]
    assert siblings[0]["discounts"][0]["description"] == "Second child discount"
    assert chidi["discounts"][0]["description"] == "Staff child discount"
    assert chidi["total"]["amount_minor"] == 7_500_000
    full = siblings[1]
    parts = full["instalments"]
    assert [p["amount"]["amount_minor"] for p in parts] == [6_000_000, 4_000_000]
    assert parts[0]["due_on"] == str(_today())  # the term began a month ago: due now
    assert full["due_on"] == parts[1]["due_on"]

    # A payment settles the parts in order.
    paid = await client.post(
        f"{FIN}/payments",
        headers={**bearer(b), **_key(41)},
        json={"student_id": full["student_id"], "amount_minor": 6_000_000, "method": "cash"},
    )
    assert paid.status_code == 201, paid.text
    after = (await client.get(f"{FIN}/invoices/{full['id']}", headers=bearer(b))).json()
    assert [p["settled"] for p in after["instalments"]] == [True, False]

    # A balance brought forward is its own kind and isn't this year's fee income.
    fwd = await client.post(
        f"{FIN}/invoices/balance-forward",
        headers=bearer(b),
        json={
            "student_id": sc["s3"]["user_id"],
            "amount_minor": 5_000_000,
            "description": "Arrears agreed with previous school",
        },
    )
    assert fwd.status_code == 201, fwd.text
    assert fwd.json()["kind"] == "balance_forward"
    accounts = await _balanced(client, b)
    assert accounts["balances_forward"] == -5_000_000
    assert (
        await client.post(
            f"{FIN}/invoices/balance-forward",
            headers=bearer(teacher),
            json={
                "student_id": sc["s3"]["user_id"],
                "amount_minor": 100,
                "description": "Old arrears",
            },
        )
    ).status_code == 403
    retired = await client.patch(
        f"{url}/{plan.json()['id']}", headers=bearer(b), json={"active": False}
    )
    assert retired.json()["active"] is False
    assert (await client.get(url, headers=bearer(b))).json() == []
