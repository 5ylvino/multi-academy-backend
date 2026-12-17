"""Importing students (with parents), staff and parents from a school's own spreadsheet."""

from __future__ import annotations

import io
from datetime import datetime
from typing import Any
from uuid import uuid4

import httpx
import pytest
from openpyxl import Workbook, load_workbook

from app.infrastructure.container import Container
from tests.integration.conftest import Mailbox
from tests.integration.helpers import bearer, finish_school_auth, section_id
from tests.integration.test_finance_flows import _school

pytestmark = pytest.mark.integration

IMP = "/api/v1/people/imports"
_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _xlsx(rows: list[list[Any]]) -> bytes:
    book = Workbook()
    ws = book.active
    assert ws is not None
    for row in rows:
        ws.append(row)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


async def _preview(
    client: httpx.AsyncClient,
    who: dict[str, Any],
    kind: str,
    rows: list[dict[str, Any]],
    **extra: Any,
) -> dict[str, Any]:
    r = await client.post(
        f"{IMP}/preview", headers=bearer(who), json={"kind": kind, "rows": rows, **extra}
    )
    assert r.status_code == 200, r.text
    result: dict[str, Any] = r.json()
    return result


def _by_number(preview: dict[str, Any]) -> dict[int, dict[str, Any]]:
    return {row["number"]: row for row in preview["rows"]}


def _codes(row: dict[str, Any]) -> set[str]:
    return {i["code"] for i in row["issues"]}


async def test_template_and_reading_a_schools_own_sheet(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox
) -> None:
    sc = await _school(client, container, mailbox, "imp-read")
    d, teacher = sc["director"], sc["teacher"]

    # Templates in both formats, with a notes sheet in Excel.
    t = await client.get(f"{IMP}/template", headers=bearer(d), params={"kind": "students"})
    assert t.status_code == 200, t.text
    assert t.headers["content-type"] == _XLSX
    book = load_workbook(io.BytesIO(t.content))
    assert book.sheetnames == ["Students", "How to fill this in"]
    header = [c.value for c in next(book["Students"].iter_rows(max_row=1))]
    assert header[:2] == ["Full name", "Admission number"]
    assert "Father's email" in header
    csv_t = await client.get(
        f"{IMP}/template", headers=bearer(d), params={"kind": "staff", "format": "csv"}
    )
    assert csv_t.content.decode("utf-8-sig").startswith("Full name,Email,Phone,Role,Section")
    fields = await client.get(f"{IMP}/fields", headers=bearer(d), params={"kind": "parents"})
    assert {f["key"]: f["need"] for f in fields.json()}["email"] == "required"
    assert (
        await client.get(f"{IMP}/template", headers=bearer(teacher), params={"kind": "staff"})
    ).status_code == 403

    # A school's own sheet: a title line, its own headers, dates and numbers as Excel keeps them.
    data = _xlsx(
        [
            ["GREENFIELD COLLEGE - STUDENT LIST 2026"],
            [],
            ["S/N", "SURNAME", "OTHER NAMES", "Sex", "D.O.B", "Adm. No", "Class",
             "Father's Name", "Father's Phone", "State of Origin", "Mother Email"],
            [1, "OKAFOR", "CHIDI", "M", datetime(2014, 3, 21), 1042, "JSS1",
             "Emeka Okafor", 8031234567, "Anambra", "ngozi@imp-read.ng"],
            [2, "BELLO", "AMINA", "F", "4/9/2013", "2026/0002", "p3", None, None, "Kano", None],
            [None, None, None, None, None, None, None, None, None, None, None],
        ]
    )  # fmt: skip
    r = await client.post(
        f"{IMP}/read",
        headers=bearer(d),
        data={"kind": "students"},
        files={"file": ("list.xlsx", data, _XLSX)},
    )
    assert r.status_code == 200, r.text
    sheet = r.json()
    assert sheet["header_row"] == 3
    assert dict(zip(sheet["headers"], sheet["suggested"], strict=True)) == {
        "S/N": None,
        "SURNAME": "last_name",
        "OTHER NAMES": "first_name",
        "Sex": "gender",
        "D.O.B": "date_of_birth",
        "Adm. No": "admission_no",
        "Class": "class",
        "Father's Name": "father_name",
        "Father's Phone": "father_phone",
        "State of Origin": None,
        "Mother Email": "mother_email",
    }
    assert [row["number"] for row in sheet["rows"]] == [4, 5]
    first = sheet["rows"][0]["cells"]
    assert (first[4], first[5], first[8]) == ("2014-03-21", "1042", "8031234567")

    # CSV with semicolons; old .xls files and oversized uploads are refused plainly.
    csv_data = b"Name;Email;Designation\nTunde Bakare;tunde@x.ng;Bursar\n"
    r = await client.post(
        f"{IMP}/read",
        headers=bearer(d),
        data={"kind": "staff"},
        files={"file": ("staff.csv", csv_data, "text/csv")},
    )
    assert r.json()["suggested"] == ["full_name", "email", "role"]
    old = await client.post(
        f"{IMP}/read",
        headers=bearer(d),
        data={"kind": "staff"},
        files={"file": ("old.xls", b"\xd0\xcf\x11\xe0" + b"\0" * 100, "application/vnd.ms-excel")},
    )
    assert old.status_code == 422
    assert old.json()["code"] == "old_excel_format"


async def test_students_with_parents_preview_then_commit(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox
) -> None:
    sc = await _school(client, container, mailbox, "imp-stu")
    d = sc["director"]
    # A parent already at the school, invited by email.
    existing = await client.post(
        "/api/v1/users",
        headers=bearer(d),
        json={"email": "mama@imp-stu.ng", "full_name": "Mama Obi", "roles": ["parent"]},
    )
    assert existing.status_code == 201, existing.text
    taken = await client.patch(
        f"/api/v1/people/{sc['s1']['user_id']}", headers=bearer(d), json={"admission_no": "OLD-1"}
    )
    assert taken.status_code == 200, taken.text

    rows: list[dict[str, Any]] = [
        # Ready: class by name in any spelling, a new father, the existing mother linked.
        {"number": 2, "values": {"last_name": "OKAFOR", "first_name": "chidi", "gender": "M",
         "date_of_birth": "21/03/2014", "class": "jss 1", "admission_no": "A-1",
         "father_name": "Emeka Okafor", "father_email": "Emeka@Imp-Stu.ng",
         "father_phone": "8031234567", "mother_email": "mama@imp-stu.ng"}},
        # Sibling: shares the father (one account, two links); gender unreadable is a warning.
        {"number": 3, "values": {"full_name": "OKAFOR, Ada", "gender": "unknown",
         "class": "P3", "father_name": "Emeka Okafor", "father_email": "emeka@imp-stu.ng"}},
        # Errors: the admission number is taken, the email belongs to a student, no such class.
        {"number": 4, "values": {"full_name": "Bad Row", "admission_no": "old-1",
         "email": "s2@imp-stu.ng", "class": "SS9"}},
        # Error: no name. Warning: the guardian has no email, so isn't added.
        {"number": 5, "values": {"full_name": " ", "guardian_name": "Aunty Bisi",
         "guardian_relationship": "aunt"}},
        # Warning: a student named Ada Obi is already here; same admission number as row 2.
        {"number": 6, "values": {"full_name": "ada obi", "admission_no": "a-1"}},
    ]  # fmt: skip
    p = await _preview(client, d, "students", rows)
    by = _by_number(p)
    assert (p["ready"], p["warnings"], p["errors"]) == (1, 1, 3)
    assert by[2]["status"] == "ready", by[2]
    assert by[2]["full_name"] == "Chidi Okafor"
    assert by[2]["class_name"] == "JSS1"
    assert [(x["relationship"], x["email"], x["action"]) for x in by[2]["parents"]] == [
        ("father", "emeka@imp-stu.ng", "invite"),
        ("mother", "mama@imp-stu.ng", "link"),
    ]
    assert by[3]["full_name"] == "Ada Okafor"
    assert [x["action"] for x in by[3]["parents"]] == ["same"]
    assert _codes(by[3]) == {"gender_unreadable"}
    assert _codes(by[4]) >= {"admission_no_taken", "email_taken", "class_not_found"}
    assert "name_missing" in _codes(by[5])
    assert "parent_email_missing" in _codes(by[5])
    assert _codes(by[6]) >= {"possible_duplicate", "duplicate_in_file"}

    # Saving with an error saves nothing.
    users_before = (
        await client.get("/api/v1/users", headers=bearer(d), params={"limit": 100})
    ).json()["items"]
    refused = await client.post(
        IMP,
        headers=bearer(d),
        json={"kind": "students", "rows": rows, "import_id": str(uuid4()), "file_name": "x.xlsx"},
    )
    assert refused.status_code == 422
    assert refused.json()["code"] == "rows_have_errors"
    assert {r["number"] for r in refused.json()["details"]["rows"]} == {4, 5, 6}
    users_after = (
        await client.get("/api/v1/users", headers=bearer(d), params={"limit": 100})
    ).json()["items"]
    assert len(users_after) == len(users_before)

    # The school fixes the rows in the preview (row 6 leaves out the duplicate number) and saves
    # the rows without errors.
    rows[5 - 2]["values"]["full_name"] = "Tolu Ade"
    rows[6 - 2]["values"]["admission_no"] = ""
    keep = [r for r in rows if r["number"] != 4]
    import_id = str(uuid4())
    saved = await client.post(
        IMP,
        headers=bearer(d),
        json={"kind": "students", "rows": keep, "import_id": import_id, "file_name": "list.xlsx"},
    )
    assert saved.status_code == 201, saved.text
    out = saved.json()
    assert (
        out["students_created"],
        out["parents_invited"],
        out["links_added"],
        out["enrolled"],
    ) == (
        4,
        1,
        3,
        2,
    )
    creds = {c["number"]: c for c in out["credentials"]}
    assert creds[2]["admission_no"] == "A-1"
    assert creds[3]["admission_no"].endswith("/0001")  # issued in the school's pattern
    assert len(creds[2]["temporary_password"]) == 14

    # The student signs in with the slip; the father was invited once and sees both children.
    signed = await client.post(
        "/api/v1/auth/sign-in",
        json={
            "school": "imp-stu",
            "admission_no": "A-1",
            "password": creds[2]["temporary_password"],
        },
    )
    assert signed.status_code == 200, signed.text
    await container.outbox.run_once()
    invites = [p for n, p in mailbox.events if n == "identity.user_invited"]
    assert [p["email"] for p in invites].count("emeka@imp-stu.ng") == 1
    accepted = await client.post(
        "/api/v1/schools/imp-stu/invites/accept",
        json={
            "token": mailbox.last_invite_token("emeka@imp-stu.ng"),
            "password": "Member-Passphrase-2026",
        },
    )
    assert accepted.status_code == 200, accepted.text
    father = await finish_school_auth(client, accepted.json(), "emeka@imp-stu.ng")
    kids = await client.get("/api/v1/me/children", headers=bearer(father))
    assert sorted(k["student_name"] for k in kids.json()) == ["Ada Okafor", "Chidi Okafor"]
    roster = await client.get(
        f"/api/v1/academics/classes/{sc['classes']['JSS1']}/roster", headers=bearer(d)
    )
    assert roster.status_code == 200, roster.text
    assert len(roster.json()) == 2  # Chidi Okeke from before, and Chidi Okafor

    # Sent twice (a double click or a retry): refused, nothing added twice.
    again = await client.post(
        IMP,
        headers=bearer(d),
        json={
            "kind": "students",
            "rows": [{"number": 9, "values": {"full_name": "Only Once"}}],
            "import_id": import_id,
        },
    )
    assert again.status_code == 409
    assert again.json()["code"] == "import_already_saved"
    history = await client.get(IMP, headers=bearer(d))
    assert [(h["kind"], h["people_created"], h["file_name"]) for h in history.json()] == [
        ("students", 5, "list.xlsx")
    ]


async def test_staff_and_parents(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox
) -> None:
    sc = await _school(client, container, mailbox, "imp-staff")
    d, bursar = sc["director"], sc["bursar"]
    rows = [
        {"number": 2, "values": {"full_name": "Kemi Ade", "email": "kemi@imp-staff.ng",
         "role": "Teacher", "section": "primary"}},
        {"number": 3, "values": {"full_name": "Sola Ojo", "email": "sola@imp-staff.ng",
         "role": "Accountant", "section": "Secondary"}},
        {"number": 4, "values": {"full_name": "No Section", "email": "ns@imp-staff.ng",
         "role": "class teacher"}},
        {"number": 5, "values": {"full_name": "Wrong Role", "email": "wr@imp-staff.ng",
         "role": "Astronaut"}},
        {"number": 6, "values": {"full_name": "No Email"}},
        {"number": 7, "values": {"full_name": "Tunde Again", "email": "teacher@imp-staff.ng"}},
    ]  # fmt: skip
    p = _by_number(await _preview(client, d, "staff", rows))
    assert p[2]["status"] == "ready"
    assert p[2]["roles"] == ["subject_teacher"]
    assert p[2]["sections"] == ["Primary"]
    assert p[3]["roles"] == ["bursar"]
    assert _codes(p[3]) == {"whole_school_staff"}
    assert "section_required" in _codes(p[4])
    assert "role_unreadable" in _codes(p[5])
    assert "email_missing" in _codes(p[6])
    assert "email_taken" in _codes(p[7])

    # One section for everyone whose row names none.
    primary = await section_id(client, d, "p4")
    p = _by_number(await _preview(client, d, "staff", rows[:3], default_section_ids=[primary]))
    assert p[4]["status"] == "ready", p[4]
    assert p[4]["sections"] == p[2]["sections"]
    saved = await client.post(
        IMP,
        headers=bearer(d),
        json={"kind": "staff", "rows": rows[:2], "import_id": str(uuid4())},
    )
    assert saved.status_code == 201, saved.text
    assert saved.json()["staff_invited"] == 2
    await container.outbox.run_once()
    assert mailbox.last_invite_token("kemi@imp-staff.ng")

    # Only leaders give leadership roles; a bursar can't import at all.
    assert (
        await client.post(
            f"{IMP}/preview",
            headers=bearer(bursar),
            json={"kind": "staff", "rows": rows[:1]},
        )
    ).status_code == 403

    # Parents: children by admission number or exact name; a parent already here is linked.
    await client.patch(
        f"/api/v1/people/{sc['s1']['user_id']}", headers=bearer(d), json={"admission_no": "P-1"}
    )
    parents = [
        {"number": 2, "values": {"full_name": "Grace Obi", "email": "grace@imp-staff.ng",
         "children": "p-1; Bola Ade", "relationship": "Mum"}},
        {"number": 3, "values": {"full_name": "Kemi Ade", "email": "kemi@imp-staff.ng",
         "children": "P-1"}},
        {"number": 4, "values": {"full_name": "Lost Parent", "email": "lost@imp-staff.ng",
         "children": "NOPE-9"}},
        {"number": 5, "values": {"full_name": "Childless", "email": "none@imp-staff.ng"}},
    ]  # fmt: skip
    p = _by_number(await _preview(client, d, "parents", parents))
    assert p[2]["status"] == "ready", p[2]
    assert p[2]["children"] == ["Ada Obi (P-1)", "Bola Ade"]
    assert "email_taken" in _codes(p[3])  # Kemi is staff
    assert "child_not_found" in _codes(p[4])
    assert p[5]["status"] == "warning"
    assert _codes(p[5]) == {"no_children"}
    saved = await client.post(
        IMP,
        headers=bearer(d),
        json={"kind": "parents", "rows": [parents[0], parents[3]], "import_id": str(uuid4())},
    )
    assert saved.status_code == 201, saved.text
    assert (saved.json()["parents_invited"], saved.json()["links_added"]) == (2, 2)
    guardians = await client.get(
        f"/api/v1/users/{sc['s1']['user_id']}/guardians", headers=bearer(d)
    )
    assert [(g["parent_name"], g["relationship"]) for g in guardians.json()] == [
        ("Grace Obi", "mother")
    ]

    # Importing Grace again with another child links, never invites twice.
    p = _by_number(
        await _preview(
            client,
            d,
            "parents",
            [{"number": 2, "values": {"email": "grace@imp-staff.ng", "children": "Chidi Okeke"}}],
        )
    )
    assert p[2]["action"] == "link", p[2]
    assert p[2]["status"] == "ready", p[2]
