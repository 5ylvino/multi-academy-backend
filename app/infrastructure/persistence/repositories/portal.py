"""Aggregate queries for the home dashboards. Every query stays inside the current school (RLS
and an explicit tenant filter)."""

from __future__ import annotations

from datetime import date
from uuid import UUID

from sqlalchemy import Select, and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.portal.repositories import DayAttendance, FeeTotals
from app.infrastructure.persistence.models.academics import EnrolmentRow
from app.infrastructure.persistence.models.assessment import SheetRow
from app.infrastructure.persistence.models.attendance import StudentMarkRow
from app.infrastructure.persistence.models.finance import (
    CheckoutRow,
    InvoiceRow,
    PaymentProofRow,
    PaymentRow,
)
from app.infrastructure.persistence.repositories.scope_state import ScopeState


class SqlPortalRepository:
    def __init__(self, session: AsyncSession, scope: ScopeState) -> None:
        self._s = session
        self._scope = scope

    @property
    def _tid(self) -> UUID:
        if self._scope.tenant_id is None:
            raise RuntimeError("Dashboards need a tenant scope.")
        return self._scope.tenant_id

    def _students_in(self, session_id: UUID, class_ids: set[UUID]) -> Select[UUID]:
        e = EnrolmentRow
        return select(e.student_id).where(
            e.tenant_id == self._tid,
            e.session_id == session_id,
            e.status == "active",
            e.class_id.in_(sorted(class_ids)),
        )

    async def class_sizes(self, session_id: UUID, class_ids: set[UUID] | None) -> dict[UUID, int]:
        e = EnrolmentRow
        stmt = (
            select(e.class_id, func.count())
            .where(e.tenant_id == self._tid, e.session_id == session_id, e.status == "active")
            .group_by(e.class_id)
        )
        if class_ids is not None:
            stmt = stmt.where(e.class_id.in_(sorted(class_ids)))
        return {cid: int(n) for cid, n in (await self._s.execute(stmt)).all()}

    async def day_attendance(self, day: date, class_ids: set[UUID] | None) -> DayAttendance:
        m = StudentMarkRow
        stmt = (
            select(m.class_id, m.status, func.count())
            .where(m.tenant_id == self._tid, m.day == day)
            .group_by(m.class_id, m.status)
        )
        if class_ids is not None:
            stmt = stmt.where(m.class_id.in_(sorted(class_ids)))
        by_status: dict[str, int] = {}
        marked: set[UUID] = set()
        for class_id, status, n in (await self._s.execute(stmt)).all():
            by_status[status] = by_status.get(status, 0) + int(n)
            marked.add(class_id)
        return DayAttendance(by_status=by_status, classes_marked=marked)

    async def fee_totals(
        self, term_id: UUID, currency: str, today: date, class_ids: set[UUID] | None
    ) -> FeeTotals:
        i = InvoiceRow
        owing = i.total_minor - i.amount_paid_minor
        open_ = i.status.in_(["issued", "partially_paid"])
        stmt = select(
            func.coalesce(func.sum(i.total_minor), 0),
            func.coalesce(func.sum(i.amount_paid_minor), 0),
            func.coalesce(func.sum(owing).filter(open_), 0),
            func.count().filter(and_(open_, i.due_on < today)),
            func.count(func.distinct(i.student_id)).filter(open_),
        ).where(
            i.tenant_id == self._tid,
            i.term_id == term_id,
            i.currency == currency,
            i.status != "void",
        )
        if class_ids is not None:
            stmt = stmt.where(i.class_id.in_(sorted(class_ids)))
        billed, paid, outstanding, overdue, owing_students = (await self._s.execute(stmt)).one()
        return FeeTotals(
            billed_minor=int(billed),
            paid_minor=int(paid),
            outstanding_minor=int(outstanding),
            overdue_invoices=int(overdue),
            students_owing=int(owing_students),
        )

    async def collected(
        self,
        start: date,
        end: date,
        currency: str,
        session_id: UUID | None,
        class_ids: set[UUID] | None,
    ) -> int:
        p = PaymentRow
        stmt = select(func.coalesce(func.sum(p.amount_minor - p.refunded_minor), 0)).where(
            p.tenant_id == self._tid,
            p.currency == currency,
            p.status == "recorded",
            p.received_on >= start,
            p.received_on <= end,
        )
        if class_ids is not None:
            if session_id is None:
                return 0
            stmt = stmt.where(p.student_id.in_(self._students_in(session_id, class_ids)))
        return int(await self._s.scalar(stmt) or 0)

    async def open_proofs(self, session_id: UUID | None, class_ids: set[UUID] | None) -> int:
        f = PaymentProofRow
        stmt = select(func.count()).where(f.tenant_id == self._tid, f.status == "submitted")
        if class_ids is not None:
            if session_id is None:
                return 0
            stmt = stmt.where(f.student_id.in_(self._students_in(session_id, class_ids)))
        return int(await self._s.scalar(stmt) or 0)

    async def checkouts_needing_review(self) -> int:
        c = CheckoutRow
        stmt = select(func.count()).where(c.tenant_id == self._tid, c.status == "needs_review")
        return int(await self._s.scalar(stmt) or 0)

    async def sheet_counts(self, term_id: UUID, class_ids: set[UUID] | None) -> dict[str, int]:
        s = SheetRow
        stmt = (
            select(s.status, func.count())
            .where(s.tenant_id == self._tid, s.term_id == term_id)
            .group_by(s.status)
        )
        if class_ids is not None:
            stmt = stmt.where(s.class_id.in_(sorted(class_ids)))
        return {status: int(n) for status, n in (await self._s.execute(stmt)).all()}
