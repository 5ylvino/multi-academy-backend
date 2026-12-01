from __future__ import annotations

import base64
from uuid import UUID

from sqlalchemy import func, insert, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.enquiries.enquiry import Enquiry, EnquiryKind, EnquiryStatus
from app.domain.shared.errors import ValidationFailed
from app.domain.shared.value_objects import Page
from app.infrastructure.persistence.models.enquiries import EnquiryRow


def _encode_cursor(enquiry_id: UUID) -> str:
    return base64.urlsafe_b64encode(enquiry_id.bytes).decode().rstrip("=")


def _decode_cursor(cursor: str) -> UUID:
    try:
        return UUID(bytes=base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
    except (ValueError, TypeError) as exc:
        raise ValidationFailed("Cursor is not valid.", details={"field": "cursor"}) from exc


def _to_domain(r: EnquiryRow) -> Enquiry:
    return Enquiry(
        id=r.id,
        reference=r.reference,
        kind=EnquiryKind(r.kind),
        name=r.name,
        email=r.email,
        phone=r.phone,
        organization=r.organization,
        message=r.message,
        status=EnquiryStatus(r.status),
        note=r.note,
        created_at=r.created_at,
        updated_at=r.updated_at,
        updated_by=r.updated_by,
    )


class SqlEnquiryRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def next_number(self) -> int:
        return int(await self._s.scalar(text("SELECT nextval('enquiry_number_seq')")))

    async def add(self, enquiry: Enquiry) -> None:
        # A plain INSERT without RETURNING: the public form writes in registry scope, where the
        # table's row security lets it add a row but not read any back.
        await self._s.execute(
            insert(EnquiryRow).values(
                id=enquiry.id,
                reference=enquiry.reference,
                kind=enquiry.kind.value,
                name=enquiry.name,
                email=enquiry.email,
                phone=enquiry.phone,
                organization=enquiry.organization,
                message=enquiry.message,
                status=enquiry.status.value,
                note=enquiry.note,
                created_at=enquiry.created_at,
                updated_at=enquiry.updated_at,
                updated_by=enquiry.updated_by,
            )
        )

    async def get(self, enquiry_id: UUID, *, for_update: bool = False) -> Enquiry | None:
        stmt = select(EnquiryRow).where(EnquiryRow.id == enquiry_id)
        if for_update:
            stmt = stmt.with_for_update()
        row = await self._s.scalar(stmt)
        return _to_domain(row) if row else None

    async def save(self, enquiry: Enquiry) -> None:
        await self._s.execute(
            update(EnquiryRow)
            .where(EnquiryRow.id == enquiry.id)
            .values(
                status=enquiry.status.value,
                note=enquiry.note,
                updated_at=enquiry.updated_at,
                updated_by=enquiry.updated_by,
            )
            .execution_options(synchronize_session=False)
        )

    async def list(
        self,
        *,
        status: EnquiryStatus | None,
        kind: EnquiryKind | None,
        search: str | None,
        cursor: str | None,
        limit: int,
    ) -> Page[Enquiry]:
        """Keyset pagination, newest first (UUIDv7 ids sort by creation time)."""
        stmt = select(EnquiryRow).order_by(EnquiryRow.id.desc()).limit(limit + 1)
        if status is not None:
            stmt = stmt.where(EnquiryRow.status == status.value)
        if kind is not None:
            stmt = stmt.where(EnquiryRow.kind == kind.value)
        if search:
            pattern = f"%{search.replace('%', '').replace('_', '')}%"
            stmt = stmt.where(
                or_(
                    EnquiryRow.organization.ilike(pattern),
                    EnquiryRow.name.ilike(pattern),
                    EnquiryRow.email.ilike(pattern),
                    EnquiryRow.reference.ilike(pattern),
                )
            )
        if cursor:
            stmt = stmt.where(EnquiryRow.id < _decode_cursor(cursor))
        rows = list((await self._s.scalars(stmt)).all())
        more = len(rows) > limit
        rows = rows[:limit]
        return Page(
            items=[_to_domain(r) for r in rows],
            next_cursor=_encode_cursor(rows[-1].id) if more and rows else None,
        )

    async def count_by_status(self) -> dict[str, int]:
        result = await self._s.execute(
            select(EnquiryRow.status, func.count()).group_by(EnquiryRow.status)
        )
        return {status: int(count) for status, count in result.all()}
