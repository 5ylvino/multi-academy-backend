"""Bringing a school over from the old system (one Postgres database per school).

The old school's tables are built in their own schema of the test database, exactly as the old
system's migrations create them, and read through the real adapter.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from decimal import Decimal

import asyncpg
import httpx
import pytest

from app.domain.shared.errors import NotFound
from app.infrastructure.container import Container
from app.infrastructure.legacy.source import PostgresLegacySource, asyncpg_dsn, redact
from app.use_cases.migration.importer import ImportReport
from tests.integration.conftest import Mailbox
from tests.integration.helpers import bearer, register_and_verify

pytestmark = pytest.mark.integration

SIGN_IN = "/api/v1/auth/sign-in"
# The old system's scrypt hash of "Secret#123".
LEGACY = (
    "scrypt$14$8$1$d353b09b1460914a80b79b75852367ed$Ry7x+BUiJPede2q3VUocpi69yY45soos8VVGIMSg7yY="
)

OLD_SCHEMA = """
CREATE TABLE users (
  id varchar(64) PRIMARY KEY, email varchar(255) NOT NULL UNIQUE, name varchar(255) NOT NULL,
  phone varchar(32) NULL, major varchar(128) NULL, password_hash varchar(255) NOT NULL,
  roles TEXT NOT NULL, permissions TEXT NOT NULL DEFAULT '[]',
  capabilities TEXT NOT NULL DEFAULT '[]', is_active boolean NOT NULL DEFAULT true,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  archived_at TIMESTAMP NULL, school_level varchar(32) NULL, gender varchar(16) NULL,
  admission_no varchar(12) NULL
);
CREATE TABLE academic_sessions (
  id varchar(64) PRIMARY KEY, name varchar(128) NOT NULL, start_date varchar(32) NULL,
  end_date varchar(32) NULL, is_current boolean NOT NULL DEFAULT false,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE academic_terms (
  id varchar(64) PRIMARY KEY, session_id varchar(64) NOT NULL, name varchar(64) NOT NULL,
  code varchar(32) NOT NULL, start_date varchar(32) NULL, end_date varchar(32) NULL,
  is_current boolean NOT NULL DEFAULT false,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE academic_classes (
  id varchar(64) PRIMARY KEY, name varchar(255) NOT NULL, code varchar(64) NOT NULL,
  school_level varchar(32) NOT NULL, class_teacher_id varchar(64) NULL, capacity int NULL,
  is_active boolean NOT NULL DEFAULT true, archived_at TIMESTAMP NULL,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE academic_subjects (
  id varchar(64) PRIMARY KEY, name varchar(255) NOT NULL, code varchar(64) NOT NULL,
  school_level varchar(32) NOT NULL, class_ids TEXT NULL,
  is_active boolean NOT NULL DEFAULT true, archived_at TIMESTAMP NULL,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE academic_class_teacher_links (
  id varchar(64) PRIMARY KEY, class_id varchar(64) NOT NULL, teacher_id varchar(64) NOT NULL,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE academic_subject_teacher_links (
  id varchar(64) PRIMARY KEY, subject_id varchar(64) NOT NULL, teacher_id varchar(64) NOT NULL,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE parent_student_links (
  id varchar(64) PRIMARY KEY, parent_id varchar(64) NOT NULL, student_id varchar(64) NOT NULL,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE student_class_enrollments (
  id varchar(64) PRIMARY KEY, student_id varchar(64) NOT NULL, class_id varchar(64) NOT NULL,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE attendance_students (
  id varchar(64) PRIMARY KEY, student_id varchar(64) NOT NULL, class_id varchar(64) NULL,
  date varchar(32) NOT NULL, status varchar(32) NOT NULL, notes text NULL,
  marked_by varchar(64) NULL, created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE academic_generated_results (
  id varchar(64) PRIMARY KEY, session_id varchar(64) NOT NULL, term_id varchar(64) NOT NULL,
  class_id varchar(64) NOT NULL, student_id varchar(64) NOT NULL,
  student_name varchar(255) NOT NULL, no_of_times_school_opened int NOT NULL DEFAULT 0,
  no_of_times_present int NOT NULL DEFAULT 0, no_of_times_absent int NOT NULL DEFAULT 0,
  student_subject_records text NOT NULL DEFAULT '[]',
  release_status varchar(32) NOT NULL DEFAULT 'pending', approved_at TIMESTAMP NULL,
  generated_by varchar(255) NOT NULL DEFAULT 'x',
  generated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE financial_invoices (
  id varchar(64) PRIMARY KEY, student_id varchar(64) NOT NULL, title varchar(255) NOT NULL,
  amount decimal(15,2) NOT NULL DEFAULT 0, term varchar(32) NOT NULL,
  status varchar(32) NOT NULL DEFAULT 'unpaid',
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE financial_payments (
  id varchar(64) PRIMARY KEY, student_id varchar(64) NOT NULL,
  amount decimal(15,2) NOT NULL DEFAULT 0, method varchar(32) NOT NULL, date varchar(32) NOT NULL,
  status varchar(32) NOT NULL DEFAULT 'completed', invoice_id varchar(64) NULL,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE financial_advance_credits (
  id varchar(64) PRIMARY KEY, student_id varchar(64) NOT NULL,
  amount decimal(15,2) NOT NULL DEFAULT 0,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""

OLD_DATA = """
INSERT INTO users (id, email, name, phone, password_hash, roles, is_active, archived_at,
                   school_level, gender, admission_no, created_at) VALUES
  ('u-dir', 'h@legacy.ng', 'Ngozi Eze', NULL, '{LEGACY}', '["owner"]', true, NULL, NULL,
   NULL, NULL, '2024-01-01'),
  ('u-t', 't@old.ng', 'Tunde  Bello', '0803 555 0101', '{LEGACY}', '["teacher"]', true, NULL,
   'primary', 'M', NULL, '2024-01-02'),
  ('u-s1', 'ada@old.ng', 'Ada Obi', NULL, '{LEGACY}', '["student"]', true, NULL, 'primary',
   'female', '2023/0042', '2024-01-03'),
  ('u-s2', 'old@old.ng', 'Left Long Ago', NULL, '{LEGACY}', '["student"]', true,
   '2025-01-01', 'primary', NULL, NULL, '2024-01-04'),
  ('u-p', 'p@old.ng', 'Mrs Obi', NULL, '$2b$10$bcryptnotusable', '["parent"]', true, NULL,
   NULL, NULL, NULL, '2024-01-05'),
  ('u-x', 'cook@old.ng', 'Cook', NULL, '{LEGACY}', '["cook"]', true, NULL, NULL, NULL, NULL,
   '2024-01-06'),
  ('u-bad', 'not-an-email', 'Bad', NULL, '{LEGACY}', '["student"]', true, NULL, NULL, NULL,
   NULL, '2024-01-07');
INSERT INTO academic_sessions (id, name, start_date, end_date, is_current) VALUES
  ('s-1', '2025/2026', '2025-09-01', '2026-07-31', true);
INSERT INTO academic_terms (id, session_id, name, code, start_date, end_date, is_current) VALUES
  ('t-1', 's-1', 'First Term', 'first', '2025-09-08', '2025-12-12', false),
  ('t-2', 's-1', 'Second Term', '2nd', '05/01/2026', '10/04/2026', false),
  ('t-3', 's-1', 'Third Term', 'third', '2026-04-27', '2026-07-24', true),
  ('t-x', 's-gone', 'Orphan', 'first', NULL, NULL, false);
INSERT INTO academic_classes (id, name, code, school_level, class_teacher_id, capacity) VALUES
  ('c-1', 'Primary 3', 'P3', 'primary', NULL, 30),
  ('c-2', 'Moon Class', 'MOON', 'university', NULL, NULL);
INSERT INTO academic_class_teacher_links (id, class_id, teacher_id) VALUES ('ct', 'c-1', 'u-t');
INSERT INTO academic_subjects (id, name, code, school_level, class_ids) VALUES
  ('sub-1', 'Mathematics', 'MTH', 'primary', '["c-1"]');
INSERT INTO academic_subject_teacher_links (id, subject_id, teacher_id) VALUES
  ('st', 'sub-1', 'u-t');
INSERT INTO parent_student_links (id, parent_id, student_id) VALUES ('ps', 'u-p', 'u-s1');
INSERT INTO student_class_enrollments (id, student_id, class_id) VALUES ('e1', 'u-s1', 'c-1');
INSERT INTO attendance_students (id, student_id, class_id, date, status, created_at) VALUES
  ('a1', 'u-s1', 'c-1', '2026-05-04', 'present', '2026-05-04'),
  ('a2', 'u-s1', 'c-1', '05/05/2026', 'absent', '2026-05-05'),
  ('a3', 'u-s1', NULL, '2026-05-06', 'late', '2026-05-06'),
  ('a4', 'u-s1', 'c-1', '2026-05-07', 'holiday', '2026-05-07'),
  ('a5', 'u-s1', 'c-1', '2019-01-01', 'present', '2026-05-08'),
  ('a6', 'u-gone', 'c-1', '2026-05-04', 'present', '2026-05-09');
INSERT INTO academic_generated_results (id, session_id, term_id, class_id, student_id,
  student_name, no_of_times_school_opened, no_of_times_present, no_of_times_absent,
  student_subject_records, release_status, approved_at) VALUES
  ('g1', 's-1', 't-1', 'c-1', 'u-s1', 'Ada Obi', 60, 58, 2,
   '[{"subjectId": "sub-1", "subject": "Mathematics", "caScore": 30, "examScore": 50,
      "totalScore": 80, "grade_title": "A", "grade_name": "Excellent"},
     {"subjectId": "sub-old", "subject": "Basic Science", "caScore": "20", "examScore": 40,
      "totalScore": 60, "grade_title": "C", "grade_name": "Credit"}]',
   'approved', '2025-12-15 09:00'),
  ('g2', 's-1', 't-1', 'c-1', 'u-s2', 'Left Long Ago', 60, 50, 10,
   '[{"subjectId": "sub-1", "subject": "Mathematics", "caScore": 25, "examScore": 45,
      "totalScore": 70, "grade_title": "B", "grade_name": "Very good"}]',
   'approved', '2025-12-15 09:00'),
  ('g3', 's-1', 't-2', 'c-1', 'u-s1', 'Ada Obi', 0, 0, 0, '[]', 'pending', NULL),
  ('g4', 's-1', 't-2', 'c-1', 'u-s2', 'Left Long Ago', 0, 0, 0, 'not json', 'approved',
   '2026-04-10 09:00');
INSERT INTO financial_invoices (id, student_id, title, amount, term, status) VALUES
  ('i1', 'u-s1', 'First term fees', 50000, 'first', 'partial'),
  ('i2', 'u-s1', 'Second term fees', 20000, 'second', 'unpaid'),
  ('i3', 'u-s1', 'Old fees', 10000, 'first', 'paid'),
  ('i4', 'u-gone', 'Fees', 1000, 'first', 'unpaid');
INSERT INTO financial_payments (id, student_id, amount, method, date, invoice_id) VALUES
  ('p1', 'u-s1', 15000, 'cash', '2025-10-01', 'i1'),
  ('p2', 'u-s1', 10000, 'cash', '2025-09-01', 'i3');
INSERT INTO financial_advance_credits (id, student_id, amount) VALUES ('ac1', 'u-s2', 5000);
""".replace("{LEGACY}", LEGACY)


@pytest.fixture
async def old_school(owner_dsn: str) -> AsyncIterator[str]:
    """A DSN that reads an old school's tables (built in their own schema)."""
    conn = await asyncpg.connect(owner_dsn)
    try:
        await conn.execute("DROP SCHEMA IF EXISTS legacy_src CASCADE; CREATE SCHEMA legacy_src")
        await conn.execute("SET search_path = legacy_src")
        await conn.execute(OLD_SCHEMA)
        await conn.execute(OLD_DATA)
        yield f"{owner_dsn}?search_path=legacy_src"
    finally:
        await conn.execute("DROP SCHEMA IF EXISTS legacy_src CASCADE")
        await conn.close()


async def _run(
    container: Container, dsn: str, *, commit: bool, slug: str = "legacy"
) -> ImportReport:
    async with PostgresLegacySource.open(dsn) as source:
        return await container.use_cases.legacy_importer.run(
            school_slug=slug, source=source, commit=commit
        )


async def test_a_school_comes_over_from_the_old_system(
    client: httpx.AsyncClient,
    container: Container,
    mailbox: Mailbox,
    old_school: str,
    owner_dsn: str,
) -> None:
    d = await register_and_verify(client, container, mailbox, slug="legacy", email="h@legacy.ng")
    h = bearer(d)

    # A dry run checks everything and saves nothing.
    dry = await _run(container, old_school, commit=False)
    assert not dry.committed
    assert dry.source_counts["users"] == 7
    users = dry.kinds["users"]
    assert (users.read, users.imported, users.matched, users.rejected_count) == (7, 4, 1, 2)
    assert any("cook@old.ng" in r for r in users.rejected)
    assert any("not-an-email" in r for r in users.rejected)
    assert any("p@old.ng" in n and "invitation" in n for n in users.notes)
    listed = await client.get("/api/v1/users?q=old.ng", headers=h)
    assert listed.json()["items"] == []

    # The real run.
    report = await _run(container, old_school, commit=True)
    assert report.committed
    k = report.kinds
    assert (k["sessions"].imported, k["terms"].imported, k["terms"].rejected_count) == (1, 3, 1)
    assert (k["classes"].imported, k["classes"].rejected_count) == (1, 1)
    assert k["subjects"].imported == 1
    assert k["enrolments"].imported == 1
    assert k["guardians"].imported == 1
    att = k["attendance"]
    assert (att.read, att.imported, att.rejected_count) == (6, 3, 3), att.rejected
    cards = k["report_cards"]
    assert (cards.read, cards.imported, cards.rejected_count) == (4, 2, 1), cards.rejected
    assert any("never approved" in n for n in cards.notes)
    fees = k["fee_balances"]
    assert (fees.read, fees.imported, fees.rejected_count) == (3, 2, 1), fees.rejected
    assert any("NGN 55,000.00 owed and NGN 5,000.00 held" in n for n in fees.notes), fees.notes

    # People: the student keeps the old password and signs in with the admission number.
    signed = await client.post(
        SIGN_IN, json={"school": "legacy", "admission_no": "2023/0042", "password": "Secret#123"}
    )
    assert signed.status_code == 200, signed.text
    conn = await asyncpg.connect(owner_dsn)
    try:
        await conn.execute("SELECT set_config('app.rls_bypass', 'on', false)")
        rows = {
            r["email"]: r
            for r in await conn.fetch(
                "SELECT email, status, roles, password_hash FROM school_users "
                "WHERE email LIKE '%@old.ng'"
            )
        }
        assert rows["ada@old.ng"]["password_hash"].startswith("$argon2id$")  # upgraded
        assert rows["old@old.ng"]["status"] == "disabled"
        assert rows["p@old.ng"]["status"] == "pending"
        assert set(rows["t@old.ng"]["roles"]) == {"subject_teacher"}
        profile = await conn.fetchrow(
            "SELECT p.gender, p.phone FROM school_user_profiles p "
            "JOIN school_users u ON u.id = p.user_id WHERE u.email = 't@old.ng'"
        )
        assert (profile["gender"], profile["phone"]) == ("male", "+2348035550101")
        marks = await conn.fetch("SELECT day, status FROM attendance_student_marks ORDER BY day")
        assert [m["status"] for m in marks] == ["present", "absent", "late"]
        mapped = await conn.fetchval("SELECT count(*) FROM legacy_id_map")
        assert mapped > 0
        current = await conn.fetchrow("SELECT number, name FROM academic_terms WHERE is_current")
        assert (current["number"], current["name"]) == (3, "Third Term")
    finally:
        await conn.close()

    # Structure is usable straight away.
    classes = (await client.get("/api/v1/academics/classes", headers=h)).json()
    p3 = next(c for c in classes if c["code"] == "P3")
    assert p3["class_teacher_id"] is not None

    # Old report cards land on each student's academic record as historical results, linked to
    # the term and subjects here; live report cards stay ones this system released.
    ada_id = await _user_id(owner_dsn, "ada@old.ng")
    old_id = await _user_id(owner_dsn, "old@old.ng")
    listed_cards = await client.get(f"/api/v1/assessment/students/{ada_id}/report-cards", headers=h)
    assert listed_cards.status_code == 200, listed_cards.text
    assert listed_cards.json() == []
    record = (await client.get(f"/api/v1/assessment/students/{ada_id}/record", headers=h)).json()
    (old_term,) = record["historical"]
    assert (old_term["term_label"], old_term["average"]) == ("First Term", "70.00")
    assert old_term["term_id"] is not None
    assert "present 58 of 60 days" in old_term["note"]
    maths = next(x for x in old_term["subjects"] if x["subject"] == "Mathematics")
    assert (maths["score"], maths["subject_id"] is not None) == ("80.00", True)

    # A move in mid-session keeps the cumulative average whole: the third term's sheet sees the
    # first term's Mathematics total as an earlier term.
    p3_id = p3["id"]
    third = await _term_id(owner_dsn, "Third Term")
    scope = {"term_id": third, "class_id": p3_id, "subject_id": maths["subject_id"]}
    sheet = await client.get("/api/v1/assessment/sheet", headers=h, params=scope)
    assert sheet.status_code == 200, sheet.text
    parts = [c["id"] for c in sheet.json()["components"]]
    marks = [{"student_id": str(ada_id), "component_id": part, "score": 1} for part in parts]
    saved = await client.put(
        "/api/v1/assessment/sheet/marks", headers=h, json={**scope, "entries": marks}
    )
    assert saved.status_code == 200, saved.text
    board = await client.get(
        f"/api/v1/assessment/terms/{third}/classes/{p3_id}/broadsheet", headers=h
    )
    assert board.status_code == 200, board.text
    ada_card = next(c for c in board.json()["cards"] if c["student"]["id"] == str(ada_id))
    ada_maths = next(x for x in ada_card["subjects"] if x["subject_name"] == "Mathematics")
    assert ada_maths["earlier_totals"][0] == "80.00"

    # Balances brought forward: what Ada owed is one open invoice, the credit is usable money.
    ada_fees = (await client.get(f"/api/v1/finance/students/{ada_id}/statement", headers=h)).json()
    assert ada_fees["net_due"]["amount_minor"] == 5_500_000
    old_fees = (await client.get(f"/api/v1/finance/students/{old_id}/statement", headers=h)).json()
    assert old_fees["credit"]["amount_minor"] == 500_000
    trial = (await client.get("/api/v1/finance/ledger/trial-balance", headers=h)).json()
    assert trial["balanced"] is True
    accounts = {r["account"]: r["balance_minor"] for r in trial["rows"]}
    assert accounts.get("fee_income", 0) == 0  # not this year's income
    assert accounts["balances_forward"] == -5_000_000
    (opening,) = (
        await client.get(f"/api/v1/finance/invoices?student_id={ada_id}", headers=h)
    ).json()["items"]
    assert (opening["kind"], opening["status"]) == ("balance_forward", "issued")
    voided = await client.post(
        f"/api/v1/finance/invoices/{opening['id']}/void",
        headers=h,
        json={"reason": "Settled in the old system after the export"},
    )
    assert voided.status_code == 200, voided.text
    trial = (await client.get("/api/v1/finance/ledger/trial-balance", headers=h)).json()
    accounts = {r["account"]: r["balance_minor"] for r in trial["rows"]}
    assert accounts.get("fee_income", 0) == 0  # a void goes back where it came from
    assert accounts["balances_forward"] == 500_000

    # Running it again brings nothing new over.
    again = await _run(container, old_school, commit=True)
    assert all(k.imported == 0 for k in again.kinds.values()), {
        n: k.imported for n, k in again.kinds.items()
    }
    assert again.kinds["users"].already == 5
    assert again.kinds["attendance"].already == 3

    trail = await client.get("/api/v1/audit-events?limit=100", headers=h)
    assert "migration.school_imported" in {e["action"] for e in trail.json()["items"]}


async def _user_id(owner_dsn: str, email: str) -> str:
    conn = await asyncpg.connect(owner_dsn)
    try:
        await conn.execute("SELECT set_config('app.rls_bypass', 'on', false)")
        return str(await conn.fetchval("SELECT id FROM school_users WHERE email = $1", email))
    finally:
        await conn.close()


async def _term_id(owner_dsn: str, name: str) -> str:
    conn = await asyncpg.connect(owner_dsn)
    try:
        await conn.execute("SELECT set_config('app.rls_bypass', 'on', false)")
        return str(await conn.fetchval("SELECT id FROM academic_terms WHERE name = $1", name))
    finally:
        await conn.close()


async def test_an_unknown_school_is_refused(container: Container, old_school: str) -> None:
    with pytest.raises(NotFound):
        await _run(container, old_school, commit=False)


async def test_older_databases_without_later_columns(owner_dsn: str) -> None:
    conn = await asyncpg.connect(owner_dsn)
    try:
        await conn.execute("DROP SCHEMA IF EXISTS legacy_v1 CASCADE; CREATE SCHEMA legacy_v1")
        await conn.execute(
            """
            CREATE TABLE legacy_v1.users (
              id varchar(64) PRIMARY KEY, email varchar(255) NOT NULL, name varchar(255) NOT NULL,
              phone varchar(32) NULL, password_hash varchar(255) NOT NULL, roles TEXT NOT NULL,
              is_active boolean NOT NULL DEFAULT true,
              created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            INSERT INTO legacy_v1.users (id, email, name, password_hash, roles)
            VALUES ('1', 'a@b.ng', 'A', 'x', '["student"]');
            CREATE TABLE legacy_v1.academic_subjects (
              id varchar(64) PRIMARY KEY, name varchar(255) NOT NULL
            );
            INSERT INTO legacy_v1.academic_subjects VALUES ('m', 'Mathematics'), ('e', 'English');
            CREATE TABLE legacy_v1.academic_results (
              id varchar(64) PRIMARY KEY, student_id varchar(64) NULL,
              class_id varchar(64) NOT NULL, subject_id varchar(64) NOT NULL,
              term_id varchar(64) NOT NULL, ca_score decimal(10,2) NULL,
              exam_score decimal(10,2) NULL, total_score decimal(10,2) NULL, grade varchar(8),
              status varchar(32) NOT NULL DEFAULT 'draft',
              created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
              updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            INSERT INTO legacy_v1.academic_results
              (id, student_id, class_id, subject_id, term_id, total_score, grade, status) VALUES
              ('r1', '1', 'c', 'm', 't', 70, 'B', 'approved'),
              ('r2', '1', 'c', 'e', 't', 60, 'C', 'approved'),
              ('r3', '1', 'c', 'm', 't2', 50, 'D', 'draft'),
              ('r4', NULL, 'c', 'm', 't', 1, 'F', 'approved');
            CREATE TABLE legacy_v1.financial_invoices (
              id varchar(64) PRIMARY KEY, student_id varchar(64) NOT NULL,
              amount decimal(15,2) NOT NULL, status varchar(32) NOT NULL
            );
            INSERT INTO legacy_v1.financial_invoices VALUES
              ('i1', '1', 1000, 'partial'), ('i2', '1', 500, 'unpaid'), ('i3', '1', 9, 'paid');
            CREATE TABLE legacy_v1.financial_payments (
              id varchar(64) PRIMARY KEY, student_id varchar(64) NOT NULL,
              amount decimal(15,2) NOT NULL, status varchar(32) NOT NULL
            );
            """
        )
        async with PostgresLegacySource.open(f"{owner_dsn}?search_path=legacy_v1") as source:
            (user,) = await source.users()
            assert (user.archived, user.gender, user.admission_no) == (False, None, None)
            assert await source.classes() == []
            assert await source.guardians() == []
            assert [b async for b in source.attendance(10)] == []
            # Results kept only per subject are grouped per student, class and term.
            first, second = await source.report_cards()
            assert (first.term_id, first.approved, second.term_id, second.approved) == (
                "t",
                True,
                "t2",
                False,
            )
            assert [r["subject"] for r in json.loads(first.subjects or "")] == [
                "English",
                "Mathematics",
            ]
            # Payments can't be tied to invoices here: part-paid ones count in full, flagged.
            (balance,) = await source.balances()
            assert (balance.owed, balance.open_invoices, balance.payments_unlinked) == (
                Decimal(1500),
                2,
                True,
            )
            counts = await source.counts()
            assert counts["users"] == 1
            assert counts["academic_results"] == 4
            # The snapshot is read-only.
            with pytest.raises(asyncpg.ReadOnlySQLTransactionError):
                await source._conn.execute("DELETE FROM legacy_v1.users")
    finally:
        await conn.execute("DROP SCHEMA IF EXISTS legacy_v1 CASCADE")
        await conn.close()


# The first layout a school database ever had (the old system's InitTenant migration): people
# only, no academic or fee tables at all.
INIT_TENANT_SCHEMA = """
CREATE TABLE users (
  id varchar(64) PRIMARY KEY, email varchar(255) NOT NULL UNIQUE, name varchar(255) NOT NULL,
  phone varchar(32) NULL, major varchar(128) NULL, password_hash varchar(255) NOT NULL,
  roles TEXT NOT NULL, permissions TEXT NOT NULL, capabilities TEXT NOT NULL,
  is_active boolean NOT NULL DEFAULT true,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""

# The tables the importer reads exactly as the old system's Phase 1 migration created them,
# before any later migration: per-subject results only, payments not linked to invoices, no
# advance credits, no archive, gender, school level or admission number columns.
PHASE_1_SCHEMA = """
CREATE TABLE users (
  id varchar(64) PRIMARY KEY, email varchar(255) NOT NULL UNIQUE, name varchar(255) NOT NULL,
  phone varchar(32) NULL, major varchar(128) NULL, password_hash varchar(255) NOT NULL,
  roles TEXT NOT NULL, permissions TEXT NOT NULL, capabilities TEXT NOT NULL,
  passport_photo_url text NULL, is_active boolean NOT NULL DEFAULT true,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE academic_sessions (
  id varchar(64) PRIMARY KEY, name varchar(128) NOT NULL, start_date varchar(32) NULL,
  end_date varchar(32) NULL, is_current boolean NOT NULL DEFAULT false,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE academic_terms (
  id varchar(64) PRIMARY KEY, session_id varchar(64) NOT NULL, name varchar(64) NOT NULL,
  code varchar(32) NOT NULL, start_date varchar(32) NULL, end_date varchar(32) NULL,
  is_current boolean NOT NULL DEFAULT false,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE academic_classes (
  id varchar(64) PRIMARY KEY, name varchar(255) NOT NULL, code varchar(64) NOT NULL,
  school_level varchar(32) NOT NULL, class_teacher_id varchar(64) NULL, capacity int NULL,
  is_active boolean NOT NULL DEFAULT true,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE academic_subjects (
  id varchar(64) PRIMARY KEY, name varchar(255) NOT NULL, code varchar(64) NOT NULL,
  school_level varchar(32) NOT NULL, description text NULL, class_ids TEXT NULL,
  is_active boolean NOT NULL DEFAULT true,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE academic_results (
  id varchar(64) PRIMARY KEY, student_id varchar(64) NULL, class_id varchar(64) NOT NULL,
  subject_id varchar(64) NOT NULL, term_id varchar(64) NOT NULL, ca_score decimal(10,2) NULL,
  exam_score decimal(10,2) NULL, total_score decimal(10,2) NULL, grade varchar(8) NULL,
  status varchar(32) NOT NULL DEFAULT 'draft',
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE academic_class_teacher_links (
  id varchar(64) PRIMARY KEY, class_id varchar(64) NOT NULL, teacher_id varchar(64) NOT NULL,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE (class_id, teacher_id)
);
CREATE TABLE academic_subject_teacher_links (
  id varchar(64) PRIMARY KEY, subject_id varchar(64) NOT NULL, teacher_id varchar(64) NOT NULL,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE (subject_id, teacher_id)
);
CREATE TABLE parent_student_links (
  id varchar(64) PRIMARY KEY, parent_id varchar(64) NOT NULL, student_id varchar(64) NOT NULL,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE (parent_id, student_id)
);
CREATE TABLE student_class_enrollments (
  id varchar(64) PRIMARY KEY, student_id varchar(64) NOT NULL, class_id varchar(64) NOT NULL,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE (student_id, class_id)
);
CREATE TABLE attendance_students (
  id varchar(64) PRIMARY KEY, student_id varchar(64) NOT NULL, class_id varchar(64) NULL,
  date varchar(32) NOT NULL, status varchar(32) NOT NULL, notes text NULL,
  marked_by varchar(64) NULL, created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE financial_payments (
  id varchar(64) PRIMARY KEY, student_id varchar(64) NOT NULL,
  amount decimal(15,2) NOT NULL DEFAULT 0, method varchar(32) NOT NULL,
  reference varchar(255) NULL, date varchar(32) NOT NULL,
  status varchar(32) NOT NULL DEFAULT 'completed',
  biometric_verified boolean NOT NULL DEFAULT false, biometric_assertion_id varchar(128) NULL,
  recorded_by varchar(64) NULL, installment_id varchar(64) NULL, provider_id varchar(64) NULL,
  provider_reference varchar(255) NULL, created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE financial_invoices (
  id varchar(64) PRIMARY KEY, student_id varchar(64) NOT NULL,
  fee_structure_id varchar(64) NULL, title varchar(255) NOT NULL,
  amount decimal(15,2) NOT NULL DEFAULT 0, term varchar(32) NOT NULL,
  session_label varchar(64) NULL, status varchar(32) NOT NULL DEFAULT 'unpaid',
  payment_plan_type varchar(32) NOT NULL DEFAULT 'full', due_date varchar(32) NULL,
  notes text NULL, created_by varchar(64) NULL,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE financial_scholarships (
  id varchar(64) PRIMARY KEY, student_id varchar(64) NOT NULL, title varchar(255) NOT NULL,
  amount decimal(15,2) NULL, percent decimal(7,2) NULL, term varchar(32) NOT NULL,
  session_label varchar(64) NULL, status varchar(32) NOT NULL DEFAULT 'active',
  notes text NULL, created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE financial_refunds (
  id varchar(64) PRIMARY KEY, payment_id varchar(64) NULL, student_id varchar(64) NOT NULL,
  amount decimal(15,2) NOT NULL DEFAULT 0, reason text NULL, method varchar(32) NOT NULL,
  status varchar(32) NOT NULL DEFAULT 'completed', processed_by varchar(64) NULL,
  date varchar(32) NOT NULL, created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""

PHASE_1_DATA = """
INSERT INTO users (id, email, name, password_hash, roles, permissions, capabilities, created_at)
VALUES
  ('d', 'h@first.ng', 'Head', '{LEGACY}', '["owner"]', '[]', '[]', '2023-01-01'),
  ('t', 't@first.ng', 'Teacher One', '{LEGACY}', '["teacher"]', '[]', '[]', '2023-01-02'),
  ('s1', 's1@first.ng', 'Chidi Okafor', '{LEGACY}', '["student"]', '[]', '[]', '2023-01-03'),
  ('s2', 's2@first.ng', 'Bisi Ade', '{LEGACY}', '["student"]', '[]', '[]', '2023-01-04');
INSERT INTO academic_sessions (id, name, start_date, end_date, is_current) VALUES
  ('ss', '2025/2026', '2025-09-01', '2026-07-31', true);
INSERT INTO academic_terms (id, session_id, name, code, start_date, end_date, is_current) VALUES
  ('t1', 'ss', 'First Term', 'first', '2025-09-08', '2025-12-12', true);
INSERT INTO academic_classes (id, name, code, school_level, class_teacher_id) VALUES
  ('c1', 'Primary 1', 'P1', 'primary', 't');
INSERT INTO academic_subjects (id, name, code, school_level, class_ids) VALUES
  ('m', 'Mathematics', 'MTH', 'primary', '["c1"]'),
  ('e', 'English', 'ENG', 'primary', '["c1"]');
INSERT INTO academic_subject_teacher_links (id, subject_id, teacher_id) VALUES ('l', 'm', 't');
INSERT INTO student_class_enrollments (id, student_id, class_id) VALUES
  ('e1', 's1', 'c1'), ('e2', 's2', 'c1');
INSERT INTO attendance_students (id, student_id, class_id, date, status) VALUES
  ('a1', 's1', 'c1', '2025-10-01', 'present');
INSERT INTO academic_results
  (id, student_id, class_id, subject_id, term_id, ca_score, exam_score, total_score, grade,
   status) VALUES
  ('r1', 's1', 'c1', 'm', 't1', 30, 50, 80, 'A', 'approved'),
  ('r2', 's1', 'c1', 'e', 't1', 25, 35, 60, 'C', 'approved'),
  ('r3', 's2', 'c1', 'm', 't1', 20, 30, 50, 'D', 'approved'),
  ('r4', 's2', 'c1', 'e', 't1', 20, 20, 40, 'E', 'approved');
INSERT INTO financial_invoices (id, student_id, title, amount, term, status) VALUES
  ('i1', 's1', 'School fees', 20000, 'first', 'partial'),
  ('i2', 's1', 'Books', 5000, 'first', 'unpaid'),
  ('i3', 's2', 'School fees', 20000, 'first', 'paid'),
  ('i4', 's2', 'Trip', 3000, 'first', 'cancelled');
INSERT INTO financial_payments (id, student_id, amount, method, date) VALUES
  ('p1', 's1', 8000, 'cash', '2025-09-10'), ('p2', 's2', 20000, 'transfer', '2025-09-10');
INSERT INTO financial_scholarships (id, student_id, title, percent, term, status) VALUES
  ('sc1', 's1', 'Sibling discount', 10, 'first', 'active'),
  ('sc2', 's2', 'Sports award', 50, 'first', 'ended');
INSERT INTO financial_refunds (id, payment_id, student_id, amount, method, date, status) VALUES
  ('rf1', 'p2', 's2', 2500, 'transfer', '2025-09-20', 'completed'),
  ('rf2', 'p2', 's2', 1000, 'transfer', '2025-09-21', 'pending');
""".replace("{LEGACY}", LEGACY)


@pytest.fixture
async def oldest_layouts(owner_dsn: str) -> AsyncIterator[tuple[str, str]]:
    """DSNs over a school database as InitTenant left it and as Phase 1 left it."""
    conn = await asyncpg.connect(owner_dsn)
    try:
        await conn.execute(
            "DROP SCHEMA IF EXISTS legacy_init CASCADE; CREATE SCHEMA legacy_init;"
            "DROP SCHEMA IF EXISTS legacy_p1 CASCADE; CREATE SCHEMA legacy_p1"
        )
        await conn.execute("SET search_path = legacy_init")
        await conn.execute(INIT_TENANT_SCHEMA)
        await conn.execute(
            "INSERT INTO users (id, email, name, password_hash, roles, permissions, capabilities)"
            " VALUES ('s', 'kid@init.ng', 'Early Kid', $1, '[\"student\"]', '[]', '[]')",
            LEGACY,
        )
        await conn.execute("SET search_path = legacy_p1")
        await conn.execute(PHASE_1_SCHEMA)
        await conn.execute(PHASE_1_DATA)
        yield (
            f"{owner_dsn}?search_path=legacy_init",
            f"{owner_dsn}?search_path=legacy_p1",
        )
    finally:
        await conn.execute(
            "DROP SCHEMA IF EXISTS legacy_init CASCADE; DROP SCHEMA IF EXISTS legacy_p1 CASCADE"
        )
        await conn.close()


async def test_a_database_with_people_only_comes_over(
    client: httpx.AsyncClient,
    container: Container,
    mailbox: Mailbox,
    oldest_layouts: tuple[str, str],
) -> None:
    init_dsn, _ = oldest_layouts
    await register_and_verify(client, container, mailbox, slug="earliest", email="h@init.ng")

    report = await _run(container, init_dsn, commit=True, slug="earliest")
    assert report.committed
    assert report.source_counts == {"users": 1}
    k = report.kinds
    assert (k["users"].read, k["users"].imported) == (1, 1)
    for kind in ("report_cards", "fee_balances", "attendance", "classes", "terms"):
        assert (k[kind].read, k[kind].imported, k[kind].rejected_count) == (0, 0, 0), kind
    signed = await client.post(
        SIGN_IN, json={"school": "earliest", "email": "kid@init.ng", "password": "Secret#123"}
    )
    assert signed.status_code == 200, signed.text


async def test_a_phase_1_database_comes_over_whole(
    client: httpx.AsyncClient,
    container: Container,
    mailbox: Mailbox,
    oldest_layouts: tuple[str, str],
    owner_dsn: str,
) -> None:
    _, p1_dsn = oldest_layouts
    d = await register_and_verify(client, container, mailbox, slug="first", email="h@first.ng")
    h = bearer(d)

    dry = await _run(container, p1_dsn, commit=False, slug="first")
    assert not dry.committed
    assert dry.source_counts["financial_scholarships"] == 2
    assert dry.source_counts["financial_refunds"] == 2

    report = await _run(container, p1_dsn, commit=True, slug="first")
    k = report.kinds
    assert (k["users"].imported, k["users"].matched) == (3, 1), k["users"].rejected
    assert (k["terms"].imported, k["classes"].imported, k["subjects"].imported) == (1, 1, 2)
    assert (k["enrolments"].imported, k["attendance"].imported) == (2, 1)
    cards = k["report_cards"]
    assert (cards.read, cards.imported, cards.rejected_count) == (2, 2, 0), cards.rejected
    fees = k["fee_balances"]
    # Bisi's invoice is paid and her trip cancelled, so only Chidi has a balance; his payment
    # can't be tied to an invoice in this layout, so both open invoices count in full.
    assert (fees.read, fees.imported, fees.rejected_count) == (1, 1, 0), fees.rejected
    assert any("s1@first.ng: part-paid invoices counted in full" in n for n in fees.notes)
    assert any("NGN 25,000.00 owed" in n for n in fees.notes), fees.notes
    # Scholarships and refunds lived beside invoices there; they are listed, not netted.
    assert any("s1@first.ng: scholarship 'Sibling discount' (10%)" in n for n in fees.notes), (
        fees.notes
    )
    assert not any("Sports award" in n for n in fees.notes)
    assert any("s2@first.ng: NGN 2,500.00 paid back in 1 refund" in n for n in fees.notes), (
        fees.notes
    )

    s1 = await _user_id(owner_dsn, "s1@first.ng")
    record = (await client.get(f"/api/v1/assessment/students/{s1}/record", headers=h)).json()
    (old_term,) = record["historical"]
    assert old_term["average"] == "70.00"
    statement = (await client.get(f"/api/v1/finance/students/{s1}/statement", headers=h)).json()
    assert statement["net_due"]["amount_minor"] == 2_500_000
    trial = (await client.get("/api/v1/finance/ledger/trial-balance", headers=h)).json()
    assert trial["balanced"] is True

    again = await _run(container, p1_dsn, commit=True, slug="first")
    assert all(x.imported == 0 for x in again.kinds.values()), {
        n: x.imported for n, x in again.kinds.items()
    }


def test_connection_strings_are_never_shown_with_a_password() -> None:
    assert redact("postgresql://me:s3cret@db:5432/x") == "postgresql://me:***@db:5432/x"
    assert asyncpg_dsn("postgresql+asyncpg://me@db/x") == "postgresql://me@db/x"
