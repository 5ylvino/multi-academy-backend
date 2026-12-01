"""The school library end to end: catalogue, copies, lending rules, reminders and returns."""

from __future__ import annotations

from datetime import timedelta

import asyncpg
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

LIB = "/api/v1/library"


async def test_library_lending(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox, owner_dsn: str
) -> None:
    sc = await _gradebook_school(client, container, mailbox, "library")
    parent = await _parent(client, container, mailbox, sc, "library")
    d, ada, bola, teacher = sc["director"], sc["s1"], sc["s2"], sc["teacher"]

    # The catalogue: automatic codes or the school's own barcodes, never the same code twice.
    tfa = {"title": "Things Fall Apart", "authors": "Chinua Achebe", "category": "Fiction"}
    bad = await client.post(f"{LIB}/books", headers=bearer(d), json={**tfa, "isbn": "978-0-435"})
    assert bad.status_code == 422
    made = await client.post(
        f"{LIB}/books", headers=bearer(d), json={**tfa, "isbn": "978-0385474542", "copies": 2}
    )
    assert made.status_code == 201, made.text
    book = made.json()
    assert [c["accession"] for c in book["copy_list"]] == ["LIB-000001", "LIB-000002"]
    assert (book["isbn"], book["available"]) == ("9780385474542", 2)
    taken = await client.post(
        f"{LIB}/books",
        headers=bearer(d),
        json={"title": "Arrow of God", "accessions": ["aog-1", "LIB-000001"]},
    )
    assert (taken.status_code, taken.json()["code"]) == (409, "accession_taken")
    assert (await client.post(f"{LIB}/books", headers=bearer(teacher), json=tfa)).status_code == 403
    found = await client.get(f"{LIB}/books", headers=bearer(ada), params={"q": "things"})
    assert [b["title"] for b in found.json()["items"]] == ["Things Fall Apart"]
    by_code = await client.get(f"{LIB}/books", headers=bearer(ada), params={"q": "lib-000002"})
    assert len(by_code.json()["items"]) == 1
    assert (await client.get(f"{LIB}/books", headers=bearer(sc["s3"]))).status_code == 200

    # Lending: one loan per copy, only to students and staff, within the school's limits.
    lent = await client.post(
        f"{LIB}/loans",
        headers=bearer(d),
        json={"accession": "lib-000001", "borrower_id": ada["user_id"]},
    )
    assert lent.status_code == 201, lent.text
    loan = lent.json()
    assert loan["due_on"] == str(_today() + timedelta(days=14))
    again = await client.post(
        f"{LIB}/loans",
        headers=bearer(d),
        json={"accession": "LIB-000001", "borrower_id": bola["user_id"]},
    )
    assert (again.status_code, again.json()["code"]) == (409, "copy_unavailable")
    to_parent = {"accession": "LIB-000002", "borrower_id": parent["user_id"]}
    assert (await client.post(f"{LIB}/loans", headers=bearer(d), json=to_parent)).status_code == 422
    rules = {"loan_days": 7, "student_limit": 1, "staff_limit": 5}
    assert (await client.put(f"{LIB}/rules", headers=bearer(d), json=rules)).status_code == 200
    second = {"accession": "LIB-000002", "borrower_id": ada["user_id"]}
    limit = await client.post(f"{LIB}/loans", headers=bearer(d), json=second)
    assert (limit.status_code, limit.json()["code"]) == (409, "loan_limit")

    # Borrowers and parents see the loan; only the borrower (or the library) renews it.
    mine = await client.get(f"{LIB}/my-loans", headers=bearer(ada))
    assert [x["title"] for x in mine.json()] == ["Things Fall Apart"]
    child = await client.get(
        f"{LIB}/my-loans", headers=bearer(parent), params={"student_id": ada["user_id"]}
    )
    assert len(child.json()) == 1
    other = await client.get(
        f"{LIB}/my-loans", headers=bearer(parent), params={"student_id": bola["user_id"]}
    )
    assert other.status_code == 403
    assert (
        await client.post(f"{LIB}/loans/{loan['id']}/renew", headers=bearer(bola))
    ).status_code == 404
    renewed = await client.post(f"{LIB}/loans/{loan['id']}/renew", headers=bearer(ada))
    assert renewed.json()["renewals"] == 1, renewed.text
    assert renewed.json()["due_on"] == str(_today() + timedelta(days=21))

    # Overdue: no renewing or borrowing, and a weekly reminder to the student and parents.
    conn = await asyncpg.connect(owner_dsn)
    try:
        async with conn.transaction():
            await conn.execute("SET LOCAL app.rls_bypass = 'on'")
            await conn.execute(
                "UPDATE library_loans SET due_on = $1 WHERE id = $2",
                _today() - timedelta(days=3),
                loan["id"],
            )
    finally:
        await conn.close()
    late = await client.post(f"{LIB}/loans/{loan['id']}/renew", headers=bearer(ada))
    assert (late.status_code, late.json()["code"]) == (409, "loan_overdue")
    rules["student_limit"] = 3
    await client.put(f"{LIB}/rules", headers=bearer(d), json=rules)
    blocked = await client.post(f"{LIB}/loans", headers=bearer(d), json=second)
    assert (blocked.status_code, blocked.json()["code"]) == (409, "loan_overdue")
    overdue = await client.get(f"{LIB}/loans", headers=bearer(d), params={"overdue": True})
    assert [x["borrower_name"] for x in overdue.json()["items"]] == ["Ada Obi"]
    assert await container.use_cases.library.remind_overdue() == 1
    assert await container.use_cases.library.remind_overdue() == 0
    for who in (ada, parent):
        assert (await _notices(client, who))[0][
            "title"
        ] == "Library book overdue: Things Fall Apart"

    # Returning by scanning; a lost book stays on record.
    back = await client.post(f"{LIB}/returns", headers=bearer(d), json={"accession": "LIB-000001"})
    assert back.json()["status"] == "returned", back.text
    twice = await client.post(f"{LIB}/returns", headers=bearer(d), json={"accession": "LIB-000001"})
    assert twice.json()["code"] == "not_on_loan"
    staff = await client.post(
        f"{LIB}/loans",
        headers=bearer(d),
        json={"accession": "LIB-000002", "borrower_id": teacher["user_id"]},
    )
    assert staff.status_code == 201, staff.text
    copies = (await client.get(f"{LIB}/books/{book['id']}", headers=bearer(d))).json()["copy_list"]
    out = next(c for c in copies if c["accession"] == "LIB-000002")
    assert (out["status"], out["borrower_name"]) == ("on_loan", "Tunde Teacher")
    public = (await client.get(f"{LIB}/books/{book['id']}", headers=bearer(ada))).json()
    assert {c["borrower_name"] for c in public["copy_list"]} == {None}
    on_loan = await client.post(
        f"{LIB}/copies/{out['id']}/withdraw", headers=bearer(d), json={"reason": "Torn"}
    )
    assert on_loan.json()["code"] == "copy_on_loan"
    lost = await client.post(f"{LIB}/loans/{staff.json()['id']}/lost", headers=bearer(d))
    assert lost.json()["status"] == "lost"
    after = (await client.get(f"{LIB}/books/{book['id']}", headers=bearer(d))).json()
    assert (after["copies"], after["available"]) == (1, 1)
    retired = await client.post(f"{LIB}/books/{book['id']}/retire", headers=bearer(d))
    assert retired.json()["active"] is False
    assert (await client.get(f"{LIB}/books/{book['id']}", headers=bearer(ada))).status_code == 404

    log = await client.get("/api/v1/audit-events", headers=bearer(d), params={"action": "library."})
    actions = [e["action"] for e in log.json()["items"]]
    assert actions.count("library.book_lent") == 2
    assert {"library.book_returned", "library.book_lost", "library.loan_renewed"} <= set(actions)
