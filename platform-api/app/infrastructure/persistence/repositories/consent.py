from __future__ import annotations

import base64
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.consent.slips import Answer, Reply, Slip, SlipKind, SlipStatus
from app.domain.shared.errors import ValidationFailed
from app.domain.shared.value_objects import Page
from app.infrastructure.persistence.models.consent import ConsentReplyRow, ConsentSlipRow
from app.infrastructure.persistence.repositories.scope_state import ScopeState


def _encode(value: UUID) -> str:
    return base64.urlsafe_b64encode(value.bytes).decode().rstrip("=")


def _decode(cursor: str) -> UUID:
    try:
        return UUID(bytes=base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
    except (ValueError, TypeError) as exc:
        raise ValidationFailed("Cursor is not valid.", details={"field": "cursor"}) from exc


def _slip(r: ConsentSlipRow) -> Slip:
    return Slip(
        id=r.id,
        tenant_id=r.tenant_id,
        title=r.title,
        details=r.details,
        kind=SlipKind(r.kind),
        school_level=r.school_level,
        class_ids=frozenset(r.class_ids),
        event_on=r.event_on,
        respond_by=r.respond_by,
        status=SlipStatus(r.status),
        created_by=r.created_by,
        created_at=r.created_at,
        updated_at=r.updated_at,
        sent_at=r.sent_at,
        closed_at=r.closed_at,
        reminded_at=r.reminded_at,
        version=r.version,
    )


def _slip_values(s: Slip) -> dict[str, object]:
    return {
        "title": s.title,
        "details": s.details,
        "kind": s.kind.value,
        "school_level": s.school_level,
        "class_ids": sorted(s.class_ids, key=str),
        "event_on": s.event_on,
        "respond_by": s.respond_by,
        "status": s.status.value,
        "updated_at": s.updated_at,
        "sent_at": s.sent_at,
        "closed_at": s.closed_at,
        "reminded_at": s.reminded_at,
        "version": s.version,
    }


def _reply(r: ConsentReplyRow) -> Reply:
    return Reply(
        slip_id=r.slip_id,
        student_id=r.student_id,
        class_id=r.class_id,
        answer=Answer(r.answer),
        answered_by=r.answered_by,
        answered_at=r.answered_at,
        note=r.note,
        changes=r.changes,
    )


class SqlConsentRepository:
    def __init__(self, session: AsyncSession, scope: ScopeState) -> None:
        self._s = session
        self._scope = scope

    @property
    def _tid(self) -> UUID:
        if self._scope.tenant_id is None:
            raise RuntimeError("Consent slips need a tenant scope.")
        return self._scope.tenant_id

    async def add_slip(self, slip: Slip) -> None:
        self._s.add(
            ConsentSlipRow(
                tenant_id=self._tid,
                id=slip.id,
                created_by=slip.created_by,
                created_at=slip.created_at,
                **_slip_values(slip),
            )
        )
        await self._s.flush()

    async def get_slip(self, slip_id: UUID, *, for_update: bool = False) -> Slip | None:
        stmt = select(ConsentSlipRow).where(
            ConsentSlipRow.tenant_id == self._tid, ConsentSlipRow.id == slip_id
        )
        if for_update:
            stmt = stmt.with_for_update()
        row = await self._s.scalar(stmt)
        return _slip(row) if row else None

    async def save_slip(self, slip: Slip) -> None:
        await self._s.execute(
            update(ConsentSlipRow)
            .where(ConsentSlipRow.tenant_id == self._tid, ConsentSlipRow.id == slip.id)
            .values(**_slip_values(slip))
        )

    async def list_slips(
        self,
        *,
        levels: frozenset[str] | None,
        status: SlipStatus | None,
        cursor: str | None,
        limit: int,
    ) -> Page[Slip]:
        c = ConsentSlipRow
        stmt = select(c).where(c.tenant_id == self._tid)
        if levels is not None:
            if not levels:
                return Page(items=[], next_cursor=None)
            stmt = stmt.where(c.school_level.in_(sorted(levels)))
        if status is not None:
            stmt = stmt.where(c.status == status.value)
        if cursor:
            stmt = stmt.where(c.id < _decode(cursor))
        rows = list(await self._s.scalars(stmt.order_by(c.id.desc()).limit(limit + 1)))
        more = len(rows) > limit
        rows = rows[:limit]
        return Page(
            items=[_slip(r) for r in rows],
            next_cursor=_encode(rows[-1].id) if more and rows else None,
        )

    async def add_replies(self, replies: list[Reply]) -> None:
        for r in replies:
            self._s.add(
                ConsentReplyRow(
                    tenant_id=self._tid,
                    slip_id=r.slip_id,
                    student_id=r.student_id,
                    class_id=r.class_id,
                    answer=r.answer.value,
                    changes=r.changes,
                )
            )
        await self._s.flush()

    async def replies(self, slip_id: UUID) -> list[Reply]:
        rows = await self._s.scalars(
            select(ConsentReplyRow).where(
                ConsentReplyRow.tenant_id == self._tid, ConsentReplyRow.slip_id == slip_id
            )
        )
        return [_reply(r) for r in rows]

    async def get_reply(
        self, slip_id: UUID, student_id: UUID, *, for_update: bool = False
    ) -> Reply | None:
        stmt = select(ConsentReplyRow).where(
            ConsentReplyRow.tenant_id == self._tid,
            ConsentReplyRow.slip_id == slip_id,
            ConsentReplyRow.student_id == student_id,
        )
        if for_update:
            stmt = stmt.with_for_update()
        row = await self._s.scalar(stmt)
        return _reply(row) if row else None

    async def save_reply(self, reply: Reply) -> None:
        await self._s.execute(
            update(ConsentReplyRow)
            .where(
                ConsentReplyRow.tenant_id == self._tid,
                ConsentReplyRow.slip_id == reply.slip_id,
                ConsentReplyRow.student_id == reply.student_id,
            )
            .values(
                answer=reply.answer.value,
                answered_by=reply.answered_by,
                answered_at=reply.answered_at,
                note=reply.note,
                changes=reply.changes,
            )
        )

    async def tally(self, slip_ids: list[UUID]) -> dict[UUID, dict[Answer, int]]:
        if not slip_ids:
            return {}
        r = ConsentReplyRow
        rows = await self._s.execute(
            select(r.slip_id, r.answer, func.count())
            .where(r.tenant_id == self._tid, r.slip_id.in_(slip_ids))
            .group_by(r.slip_id, r.answer)
        )
        out: dict[UUID, dict[Answer, int]] = {}
        for slip_id, answer, count in rows.all():
            out.setdefault(slip_id, {})[Answer(answer)] = int(count)
        return out

    async def slips_for_students(
        self, student_ids: set[UUID], limit: int
    ) -> list[tuple[Slip, Reply]]:
        if not student_ids:
            return []
        rows = await self._s.execute(
            select(ConsentSlipRow, ConsentReplyRow)
            .join(
                ConsentReplyRow,
                (ConsentReplyRow.tenant_id == ConsentSlipRow.tenant_id)
                & (ConsentReplyRow.slip_id == ConsentSlipRow.id),
            )
            .where(
                ConsentSlipRow.tenant_id == self._tid,
                ConsentReplyRow.student_id.in_(sorted(student_ids)),
                ConsentSlipRow.status != SlipStatus.DRAFT.value,
            )
            .order_by(ConsentSlipRow.respond_by.desc(), ConsentSlipRow.id)
            .limit(limit)
        )
        return [(_slip(s), _reply(r)) for s, r in rows.all()]
