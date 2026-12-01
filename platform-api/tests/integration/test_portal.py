"""The home screen: each person gets the cards that apply to them, with the same visibility
rules as the full screens."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from app.infrastructure.container import Container
from tests.integration.conftest import Mailbox
from tests.integration.helpers import bearer
from tests.integration.test_finance_flows import ACA, FIN, _fee, _key, _member, _school
from tests.integration.test_payment_proofs_flows import _parent

pytestmark = pytest.mark.integration

ATT = "/api/v1/attendance"


async def _home(client: httpx.AsyncClient, who: dict[str, Any]) -> dict[str, Any]:
    r = await client.get("/api/v1/portal/home", headers=bearer(who))
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


async def test_home_cards_for_each_person(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox
) -> None:
    sc = await _school(client, container, mailbox, "home")
    d, b = sc["director"], sc["bursar"]
    p3 = sc["classes"]["P3"]
    teacher = sc["teacher"]
    r = await client.patch(
        f"{ACA}/classes/{p3}", headers=bearer(d), json={"class_teacher_id": teacher["user_id"]}
    )
    assert r.status_code == 200, r.text
    parent = await _parent(client, container, mailbox, sc, "home")

    # Fees: bill the term and take a part payment for s1.
    await _fee(client, b, name="Tuition", amount_minor=10_000_000)
    assert (await client.post(f"{FIN}/billing-runs", headers=bearer(b), json={})).status_code == 200
    paid = await client.post(
        f"{FIN}/payments",
        headers={**bearer(b), **_key(1)},
        json={"student_id": sc["s1"]["user_id"], "amount_minor": 4_000_000, "method": "cash"},
    )
    assert paid.status_code == 201, paid.text

    # Today's register for P3: s1 present, s2 absent.
    taken = await client.post(
        f"{ATT}/classes/{p3}/register",
        headers=bearer(teacher),
        json={
            "entries": [
                {"student_id": sc["s1"]["user_id"], "status": "present"},
                {"student_id": sc["s2"]["user_id"], "status": "absent"},
            ]
        },
    )
    assert taken.status_code == 201, taken.text

    # The parent sees only their own child.
    home = await _home(client, parent)
    assert home["teaching"] is None
    assert home["finance"] is None
    assert home["school"] is None
    (child,) = home["family"]
    assert child["full_name"] == "Ada Obi"
    assert child["class_name"] == "P3"
    assert child["today"] == "present"
    assert child["fees_due"] == {"minor": 6_000_000, "currency": "NGN"}
    assert child["latest_report_card"] is None
    assert child["bus_today"] is None
    assert child["away_on_exeat"] is False

    # A student sees themselves.
    (me,) = (await _home(client, sc["s2"]))["family"]
    assert (me["full_name"], me["today"], me["days_absent"]) == ("Bola Ade", "absent", 1)

    # The class teacher sees their class and that today's register is taken.
    teaching = (await _home(client, teacher))["teaching"]
    assert teaching["classes"] == [
        {
            "class_id": p3,
            "name": "P3",
            "students": 2,
            "register_taken": True,
            "is_class_teacher": True,
        }
    ]

    # The bursar sees this term's money.
    finance = (await _home(client, b))["finance"]
    assert finance["billed"] == {"minor": 30_000_000, "currency": "NGN"}
    assert finance["paid"] == {"minor": 4_000_000, "currency": "NGN"}
    assert finance["outstanding"] == {"minor": 26_000_000, "currency": "NGN"}
    assert finance["collected_today"] == {"minor": 4_000_000, "currency": "NGN"}
    assert finance["students_owing"] == 3

    # The director sees the whole school.
    school = (await _home(client, d))["school"]
    assert school["students_on_roll"] == 3
    assert school["classes"] == 2
    assert school["registers_taken"] == 1
    assert school["attendance_today"] == {"absent": 1, "present": 1}
    assert (await _home(client, d))["finance"]["billed"]["minor"] == 30_000_000

    # A secondary principal sees only secondary.
    principal = await _member(
        client,
        container,
        mailbox,
        d,
        slug="home",
        email="p@home.ng",
        role="principal",
        name="Pat Principal",
    )
    view = await _home(client, principal)
    assert view["whole_school"] is False
    assert view["school"]["students_on_roll"] == 1
    assert view["school"]["registers_taken"] == 0
    assert view["school"]["attendance_today"] == {}


async def test_home_is_cached_briefly(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox
) -> None:
    sc = await _school(client, container, mailbox, "cache")
    first = await _home(client, sc["director"])
    second = await _home(client, sc["director"])
    assert first["generated_at"] == second["generated_at"]
