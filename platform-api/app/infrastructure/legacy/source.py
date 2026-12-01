"""Reads one school's database from the old system (one Postgres database per school).

Everything is read inside a single read-only ``REPEATABLE READ`` transaction, so the import
sees one consistent picture even while the old system is still taking writes. Columns added by
later old-system migrations (``archived_at``, ``gender``, ``admission_no``, ``school_level``)
are read when present and treated as empty when not, and a link table that an older school
never created reads as empty, so any school's database can be imported whatever its age.

Nothing here writes to the old database.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from decimal import Decimal
from typing import Any, Self

import asyncpg

from app.use_cases.migration.source import (
    OldAttendance,
    OldBalance,
    OldClass,
    OldFeeAdjustment,
    OldLink,
    OldReportCard,
    OldSession,
    OldSubject,
    OldTerm,
    OldUser,
)

_TABLES = (
    "users",
    "academic_sessions",
    "academic_terms",
    "academic_classes",
    "academic_subjects",
    "academic_class_teacher_links",
    "academic_subject_teacher_links",
    "parent_student_links",
    "student_class_enrollments",
    "attendance_students",
    "academic_generated_results",
    "academic_results",
    "financial_invoices",
    "financial_payments",
    "financial_advance_credits",
    "financial_scholarships",
    "financial_refunds",
)
# Older schools have per-subject rows only; group them the way the old system's own
# migration to generated results did (the term's session stands in for the missing one).
_GROUPED_RESULTS = """
SELECT 'grouped:' || ar.student_id || ':' || ar.class_id || ':' || ar.term_id AS id,
       ar.term_id, ar.class_id, ar.student_id,
       json_agg(json_build_object(
         'subjectId', ar.subject_id, 'subject', sub.name, 'caScore', ar.ca_score,
         'examScore', ar.exam_score, 'totalScore', ar.total_score, 'grade_title', ar.grade
       ) ORDER BY sub.name)::text AS student_subject_records,
       CASE WHEN bool_and(ar.status = 'approved') THEN 'approved' ELSE 'pending' END
         AS release_status,
       NULL::timestamp AS approved_at, MAX(ar.updated_at) AS generated_at,
       0 AS no_of_times_school_opened, 0 AS no_of_times_present, 0 AS no_of_times_absent
FROM academic_results ar
LEFT JOIN academic_subjects sub ON sub.id = ar.subject_id
WHERE ar.student_id IS NOT NULL
GROUP BY ar.student_id, ar.class_id, ar.term_id
ORDER BY MIN(ar.created_at), 1
"""
_OPEN_INVOICES = """
SELECT i.student_id, i.status, i.amount, COALESCE(p.paid, 0) AS paid
FROM financial_invoices i
LEFT JOIN (
  SELECT invoice_id, SUM(amount) AS paid FROM financial_payments
  WHERE status = 'completed' AND invoice_id IS NOT NULL GROUP BY invoice_id
) p ON p.invoice_id = i.id
WHERE i.status IN ('unpaid', 'partial')
"""
_OPEN_INVOICES_UNLINKED = """
SELECT student_id, status, amount, 0 AS paid FROM financial_invoices
WHERE status IN ('unpaid', 'partial')
"""
_CREDITS = """
SELECT student_id, SUM(amount) AS credit FROM financial_advance_credits GROUP BY student_id
"""
_REFUNDS = """
SELECT student_id, SUM(amount) AS amount, COUNT(*) AS n FROM financial_refunds
WHERE status = 'completed' GROUP BY student_id ORDER BY student_id
"""
_IDENT = re.compile(r"^[a-z_][a-z0-9_]*$")


def asyncpg_dsn(dsn: str) -> str:
    """Accept a SQLAlchemy-style URL too (``postgresql+asyncpg://``)."""
    return re.sub(r"^postgres(?:ql)?\+\w+://", "postgresql://", dsn)


def redact(dsn: str) -> str:
    """The DSN with any password removed, for messages and logs."""
    return re.sub(r"://([^:/@]+):[^@]*@", r"://\1:***@", dsn)


class PostgresLegacySource:
    """A :class:`~app.use_cases.migration.source.LegacySource` over an old school database."""

    def __init__(self, conn: asyncpg.Connection, columns: dict[str, set[str]]) -> None:
        self._conn = conn
        self._columns = columns

    @classmethod
    @asynccontextmanager
    async def open(cls, dsn: str, *, connect_timeout: float = 30.0) -> AsyncIterator[Self]:
        conn: asyncpg.Connection = await asyncpg.connect(
            asyncpg_dsn(dsn),
            timeout=connect_timeout,
            server_settings={
                "application_name": "masms-legacy-import",
                "default_transaction_read_only": "on",
            },
        )
        try:
            tx = conn.transaction(isolation="repeatable_read", readonly=True)
            await tx.start()
            try:
                rows = await conn.fetch(
                    """
                    SELECT table_name, column_name FROM information_schema.columns
                    WHERE table_schema = current_schema() AND table_name = ANY($1::text[])
                    """,
                    list(_TABLES),
                )
                columns: dict[str, set[str]] = {}
                for row in rows:
                    columns.setdefault(row["table_name"], set()).add(row["column_name"])
                yield cls(conn, columns)
            finally:
                await tx.rollback()
        finally:
            await conn.close()

    # ---- helpers -------------------------------------------------------------------------

    def _has(self, table: str) -> bool:
        return table in self._columns

    async def _select(
        self, table: str, columns: tuple[str, ...], optional: dict[str, str] | None = None
    ) -> list[asyncpg.Record]:
        """Rows of an old table, oldest first. A table this school never had reads as empty.

        ``optional`` names columns that later old-system migrations added, with their type;
        one this school's database predates reads as NULL. Every table and column name comes
        from this module, never from input, and is still checked before it reaches SQL.
        """
        present = self._columns.get(table)
        if present is None:
            return []
        for name in (table, *columns, *(optional or {})):
            if not _IDENT.match(name):  # pragma: no cover - names are ours
                raise ValueError(name)
        parts = [f'"{c}"' for c in columns]
        for name, cast in (optional or {}).items():
            parts.append(f'"{name}"' if name in present else f"NULL::{cast} AS {name}")
        sql = f"SELECT {', '.join(parts)} FROM {table} ORDER BY created_at, id"  # noqa: S608
        return list(await self._conn.fetch(sql))

    # ---- LegacySource --------------------------------------------------------------------

    async def users(self) -> list[OldUser]:
        rows = await self._select(
            "users",
            ("id", "email", "name", "phone", "password_hash", "roles", "is_active"),
            {
                "archived_at": "timestamp",
                "school_level": "text",
                "gender": "text",
                "admission_no": "text",
            },
        )
        return [
            OldUser(
                id=str(r["id"]),
                email=str(r["email"] or ""),
                name=str(r["name"] or ""),
                phone=r["phone"],
                password_hash=r["password_hash"],
                roles=r["roles"],
                is_active=bool(r["is_active"]),
                archived=r["archived_at"] is not None,
                school_level=r["school_level"],
                gender=r["gender"],
                admission_no=r["admission_no"],
            )
            for r in rows
        ]

    async def sessions(self) -> list[OldSession]:
        rows = await self._select(
            "academic_sessions", ("id", "name", "start_date", "end_date", "is_current")
        )
        return [
            OldSession(
                id=str(r["id"]),
                name=str(r["name"]),
                start_date=r["start_date"],
                end_date=r["end_date"],
                is_current=bool(r["is_current"]),
            )
            for r in rows
        ]

    async def terms(self) -> list[OldTerm]:
        rows = await self._select(
            "academic_terms",
            ("id", "session_id", "name", "code", "start_date", "end_date", "is_current"),
        )
        return [
            OldTerm(
                id=str(r["id"]),
                session_id=str(r["session_id"]),
                name=str(r["name"]),
                code=r["code"],
                start_date=r["start_date"],
                end_date=r["end_date"],
                is_current=bool(r["is_current"]),
            )
            for r in rows
        ]

    async def classes(self) -> list[OldClass]:
        rows = await self._select(
            "academic_classes",
            ("id", "name", "code", "school_level", "class_teacher_id", "capacity", "is_active"),
            {"archived_at": "timestamp"},
        )
        return [
            OldClass(
                id=str(r["id"]),
                name=str(r["name"]),
                code=r["code"],
                school_level=r["school_level"],
                class_teacher_id=r["class_teacher_id"],
                capacity=r["capacity"],
                active=bool(r["is_active"]) and r["archived_at"] is None,
            )
            for r in rows
        ]

    async def subjects(self) -> list[OldSubject]:
        rows = await self._select(
            "academic_subjects",
            ("id", "name", "code", "school_level", "is_active"),
            {"class_ids": "text", "archived_at": "timestamp"},
        )
        return [
            OldSubject(
                id=str(r["id"]),
                name=str(r["name"]),
                code=r["code"],
                school_level=r["school_level"],
                class_ids=r["class_ids"],
                active=bool(r["is_active"]) and r["archived_at"] is None,
            )
            for r in rows
        ]

    async def _links(self, table: str, left: str, right: str) -> list[OldLink]:
        rows = await self._select(table, (left, right, "created_at"))
        return [
            OldLink(left=str(r[left]), right=str(r[right]), created_at=r["created_at"])
            for r in rows
        ]

    async def class_teachers(self) -> list[OldLink]:
        return await self._links("academic_class_teacher_links", "class_id", "teacher_id")

    async def subject_teachers(self) -> list[OldLink]:
        return await self._links("academic_subject_teacher_links", "subject_id", "teacher_id")

    async def guardians(self) -> list[OldLink]:
        return await self._links("parent_student_links", "parent_id", "student_id")

    async def enrolments(self) -> list[OldLink]:
        return await self._links("student_class_enrollments", "student_id", "class_id")

    async def report_cards(self) -> list[OldReportCard]:
        if self._has("academic_generated_results"):
            rows = await self._select(
                "academic_generated_results",
                (
                    "id",
                    "term_id",
                    "class_id",
                    "student_id",
                    "student_subject_records",
                    "release_status",
                    "approved_at",
                    "generated_at",
                    "no_of_times_school_opened",
                    "no_of_times_present",
                    "no_of_times_absent",
                ),
            )
        elif self._has("academic_results"):
            rows = list(await self._conn.fetch(_GROUPED_RESULTS))
        else:
            return []
        return [
            OldReportCard(
                id=str(r["id"]),
                term_id=str(r["term_id"]),
                class_id=str(r["class_id"]),
                student_id=str(r["student_id"]),
                subjects=r["student_subject_records"],
                approved=str(r["release_status"]).lower() == "approved",
                approved_at=r["approved_at"],
                generated_at=r["generated_at"],
                days_open=int(r["no_of_times_school_opened"] or 0),
                days_present=int(r["no_of_times_present"] or 0),
                days_absent=int(r["no_of_times_absent"] or 0),
            )
            for r in rows
        ]

    async def balances(self) -> list[OldBalance]:
        owed: dict[str, Decimal] = {}
        count: dict[str, int] = {}
        unlinked: set[str] = set()
        if self._has("financial_invoices"):
            linked = "invoice_id" in self._columns.get("financial_payments", set())
            for r in await self._conn.fetch(_OPEN_INVOICES if linked else _OPEN_INVOICES_UNLINKED):
                who = str(r["student_id"])
                left = max(Decimal(r["amount"] or 0) - Decimal(r["paid"] or 0), Decimal(0))
                owed[who] = owed.get(who, Decimal(0)) + left
                count[who] = count.get(who, 0) + 1
                if not linked and str(r["status"]) == "partial":
                    unlinked.add(who)
        credit: dict[str, Decimal] = {}
        if self._has("financial_advance_credits"):
            for r in await self._conn.fetch(_CREDITS):
                credit[str(r["student_id"])] = Decimal(r["credit"] or 0)
        return [
            OldBalance(
                student_id=who,
                owed=owed.get(who, Decimal(0)),
                credit=credit.get(who, Decimal(0)),
                open_invoices=count.get(who, 0),
                payments_unlinked=who in unlinked,
            )
            for who in sorted(set(owed) | set(credit))
        ]

    async def fee_adjustments(self) -> list[OldFeeAdjustment]:
        out: list[OldFeeAdjustment] = []
        for r in await self._select(
            "financial_scholarships",
            ("student_id", "title", "amount", "percent", "status"),
            {"archived_at": "timestamp"},
        ):
            if str(r["status"]).lower() != "active" or r["archived_at"] is not None:
                continue
            out.append(
                OldFeeAdjustment(
                    student_id=str(r["student_id"]),
                    kind="scholarship",
                    title=str(r["title"]),
                    amount=None if r["amount"] is None else Decimal(r["amount"]),
                    percent=None if r["percent"] is None else Decimal(r["percent"]),
                )
            )
        if self._has("financial_refunds"):
            for r in await self._conn.fetch(_REFUNDS):
                out.append(
                    OldFeeAdjustment(
                        student_id=str(r["student_id"]),
                        kind="refund",
                        title="Refunds",
                        amount=Decimal(r["amount"] or 0),
                        percent=None,
                        count=int(r["n"]),
                    )
                )
        return out

    async def attendance(self, batch: int) -> AsyncIterator[list[OldAttendance]]:
        if not self._has("attendance_students"):
            return
        cursor = self._conn.cursor(
            "SELECT student_id, class_id, date, status, notes, marked_by "
            "FROM attendance_students ORDER BY created_at, id",
            prefetch=batch,
        )
        chunk: list[OldAttendance] = []
        async for r in cursor:
            chunk.append(
                OldAttendance(
                    student_id=str(r["student_id"]),
                    class_id=r["class_id"],
                    date=str(r["date"]),
                    status=str(r["status"]),
                    notes=r["notes"],
                    marked_by=r["marked_by"],
                )
            )
            if len(chunk) >= batch:
                yield chunk
                chunk = []
        if chunk:
            yield chunk

    async def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for table in _TABLES:
            if self._has(table):
                value: Any = await self._conn.fetchval(
                    f"SELECT count(*) FROM {table}"  # noqa: S608 - a constant
                )
                out[table] = int(value)
        return out
