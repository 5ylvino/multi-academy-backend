from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.documents.document import (
    CrestType,
    Document,
    DocumentKind,
    DocumentStatus,
    Letterhead,
)
from app.infrastructure.persistence.models.documents import DocumentRow, LetterheadRow
from app.infrastructure.persistence.repositories.scope_state import ScopeState


def _doc(r: DocumentRow) -> Document:
    return Document(
        id=r.id,
        tenant_id=r.tenant_id,
        kind=DocumentKind(r.kind),
        subject_id=r.subject_id,
        reference=r.reference,
        requested_by=r.requested_by,
        fingerprint=r.fingerprint,
        content=dict(r.content),
        status=DocumentStatus(r.status),
        created_at=r.created_at,
        expires_at=r.expires_at,
        attempts=r.attempts,
        file_key=r.file_key,
        size_bytes=r.size_bytes,
        sha256=r.sha256,
        failure=r.failure,
        ready_at=r.ready_at,
    )


class SqlDocumentRepository:
    def __init__(self, session: AsyncSession, scope: ScopeState) -> None:
        self._s = session
        self._scope = scope

    @property
    def _tid(self) -> UUID:
        if self._scope.tenant_id is None:
            raise RuntimeError("Documents need a tenant scope.")
        return self._scope.tenant_id

    async def add(self, document: Document) -> None:
        self._s.add(
            DocumentRow(
                tenant_id=document.tenant_id,
                id=document.id,
                kind=document.kind.value,
                subject_id=document.subject_id,
                reference=document.reference,
                requested_by=document.requested_by,
                fingerprint=document.fingerprint,
                content=document.content,
                status=document.status.value,
                attempts=document.attempts,
                created_at=document.created_at,
                expires_at=document.expires_at,
            )
        )
        await self._s.flush()

    async def get(self, document_id: UUID, *, for_update: bool = False) -> Document | None:
        stmt = select(DocumentRow).where(
            DocumentRow.tenant_id == self._tid, DocumentRow.id == document_id
        )
        if for_update:
            stmt = stmt.with_for_update()
        row = await self._s.scalar(stmt)
        return _doc(row) if row else None

    async def reusable(
        self, requested_by: UUID, fingerprint: str, now: datetime
    ) -> Document | None:
        d = DocumentRow
        row = await self._s.scalar(
            select(d)
            .where(
                d.tenant_id == self._tid,
                d.requested_by == requested_by,
                d.fingerprint == fingerprint,
                d.status != DocumentStatus.FAILED.value,
                d.expires_at > now,
            )
            .order_by(d.created_at.desc())
            .limit(1)
        )
        return _doc(row) if row else None

    async def save(self, document: Document) -> None:
        row = await self._s.get(DocumentRow, (document.tenant_id, document.id))
        if row is None:
            raise RuntimeError("Save a document that was loaded first.")
        row.status = document.status.value
        row.attempts = document.attempts
        row.file_key = document.file_key
        row.size_bytes = document.size_bytes
        row.sha256 = document.sha256
        row.failure = document.failure
        row.ready_at = document.ready_at
        await self._s.flush()

    async def expired(self, now: datetime, limit: int) -> list[Document]:
        """Across schools when the scope is the platform (the clean-up job), else this school."""
        stmt = select(DocumentRow).where(DocumentRow.expires_at <= now)
        if self._scope.tenant_id is not None:
            stmt = stmt.where(DocumentRow.tenant_id == self._scope.tenant_id)
        rows = await self._s.scalars(
            stmt.order_by(DocumentRow.expires_at).limit(limit).with_for_update(skip_locked=True)
        )
        return [_doc(r) for r in rows]

    async def delete(self, document_id: UUID) -> None:
        await self._s.execute(delete(DocumentRow).where(DocumentRow.id == document_id))

    async def letterhead(self) -> Letterhead | None:
        r = await self._s.get(LetterheadRow, self._tid)
        if r is None:
            return None
        return Letterhead(
            tenant_id=r.tenant_id,
            address=r.address,
            phone=r.phone,
            email=r.email,
            website=r.website,
            motto=r.motto,
            crest_key=r.crest_key,
            crest_type=CrestType(r.crest_type) if r.crest_type else None,
            crest_sha256=r.crest_sha256,
            updated_at=r.updated_at,
            updated_by=r.updated_by,
        )

    async def save_letterhead(self, letterhead: Letterhead) -> None:
        values = {
            "address": letterhead.address,
            "phone": letterhead.phone,
            "email": letterhead.email,
            "website": letterhead.website,
            "motto": letterhead.motto,
            "crest_key": letterhead.crest_key,
            "crest_type": letterhead.crest_type.value if letterhead.crest_type else None,
            "crest_sha256": letterhead.crest_sha256,
            "updated_at": letterhead.updated_at,
            "updated_by": letterhead.updated_by,
        }
        stmt = insert(LetterheadRow).values(tenant_id=self._tid, **values)
        await self._s.execute(
            stmt.on_conflict_do_update(index_elements=[LetterheadRow.tenant_id], set_=values)
        )
