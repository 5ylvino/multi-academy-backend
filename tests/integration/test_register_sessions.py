"""Morning and afternoon registers, register settings and absence alerts, end to end."""

from __future__ import annotations

from datetime import timedelta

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

ATT = "/api/v1/attendance"


async def test_two_registers_and_absence_alerts(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox
) -> None:
    sc = await _gradebook_school(client, container, mailbox, "registers")
    parent = await _parent(client, container, mailbox, sc, "registers")
    d, teacher = sc["director"], sc["teacher"]
    p3 = sc["classes"]["P3"]
    ada, bola = sc["s1"]["user_id"], sc["s2"]["user_id"]
    yesterday, today = _today() - timedelta(days=1), _today()
    url = f"{ATT}/classes/{p3}/register"

    def register(day: object, period: str, ada_status: str) -> dict[str, object]:
        return {
            "day": str(day),
            "period": period,
            "entries": [
                {"student_id": ada, "status": ada_status},
                {"student_id": bola, "status": "present"},
            ],
        }

    assert (await client.get(f"{ATT}/register-settings", headers=bearer(teacher))).json() == {
        "registers_per_day": 1,
        "absence_alerts": True,
        "alert_after_absences": 3,
        "low_attendance_percent": 90,
    }
    off = await client.post(
        url, headers=bearer(teacher), json=register(today, "afternoon", "absent")
    )
    assert (off.status_code, off.json()["code"]) == (422, "afternoon_register_off"), off.text
    assert (
        await client.patch(
            f"{ATT}/register-settings", headers=bearer(teacher), json={"registers_per_day": 2}
        )
    ).status_code == 403
    on = await client.patch(
        f"{ATT}/register-settings", headers=bearer(d), json={"registers_per_day": 2}
    )
    assert on.json()["registers_per_day"] == 2, on.text

    # Ada is away yesterday morning: her guardian hears the same day.
    first = await client.post(
        url, headers=bearer(teacher), json=register(yesterday, "morning", "absent")
    )
    assert first.status_code == 201, first.text
    told = [n for n in await _notices(client, parent) if "absent" in n["title"]]
    assert [n["title"] for n in told] == ["Ada was marked absent"]
    assert "morning register" in told[0]["body"]

    # The afternoon is a separate register; the same day can't be marked twice per period.
    again = await client.post(
        url, headers=bearer(teacher), json=register(yesterday, "morning", "present")
    )
    assert sorted(again.json()["already_marked"]) == sorted([ada, bola])
    for day, period in ((yesterday, "afternoon"), (today, "morning")):
        r = await client.post(url, headers=bearer(teacher), json=register(day, period, "absent"))
        assert r.json()["recorded"] == 2, r.text

    # Third absence in a row: the class teacher is told once.
    def runs(items: list[dict[str, object]]) -> list[object]:
        return [n["title"] for n in items if "in a row" in str(n["title"])]

    assert runs(await _notices(client, teacher)) == ["Ada Obi has missed 3 registers in a row"]
    r = await client.post(url, headers=bearer(teacher), json=register(today, "afternoon", "absent"))
    assert r.status_code == 201
    assert len(runs(await _notices(client, teacher))) == 1
    assert len([n for n in await _notices(client, parent) if "absent" in n["title"]]) == 4

    afternoon = await client.get(
        url, headers=bearer(teacher), params={"date": str(yesterday), "period": "afternoon"}
    )
    assert afternoon.json()["period"] == "afternoon"
    assert {e["student_id"]: e["status"] for e in afternoon.json()["entries"]}[ada] == "absent"
    fixed = await client.post(
        f"{ATT}/classes/{p3}/corrections",
        headers=bearer(teacher),
        json={
            "day": str(yesterday),
            "period": "afternoon",
            "student_id": ada,
            "status": "excused",
            "reason": "Hospital appointment, letter seen",
        },
    )
    assert fixed.json()["status"] == "excused", fixed.text

    # Totals count register sessions; Ada is below the school's threshold.
    summary = (await client.get(f"{ATT}/students/{ada}/summary", headers=bearer(teacher))).json()
    assert (summary["absent"], summary["excused"]) == (3, 1)
    assert summary["below_threshold"] is True
    bola_sum = (await client.get(f"{ATT}/students/{bola}/summary", headers=bearer(teacher))).json()
    assert (bola_sum["present"], bola_sum["below_threshold"]) == (4, False)
