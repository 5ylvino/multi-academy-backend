"""Worker side: lays out a requested document, renders the PDF and stores it.

Handles ``documents.requested`` from the outbox. Delivery is at least once, so a document that is
already made is skipped. A failure is counted and re-raised so the outbox retries with backoff;
after the last attempt the document is marked failed and the person sees a plain message.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Mapping
from typing import Any
from uuid import UUID

import structlog

from app.domain.documents.document import Document, DocumentStatus, Letterhead
from app.domain.shared.errors import NotFound
from app.use_cases.documents.layouts import build
from app.use_cases.shared.ports import Clock, ObjectStore, Scope, UnitOfWorkFactory
from app.use_cases.shared.printable import PdfRenderer, PrintHeader

_log = structlog.get_logger(__name__)


class RenderDocument:
    def __init__(
        self,
        *,
        uow_factory: UnitOfWorkFactory,
        clock: Clock,
        store: ObjectStore,
        renderer: PdfRenderer,
    ) -> None:
        self._uow_factory = uow_factory
        self._clock = clock
        self._store = store
        self._renderer = renderer

    async def __call__(self, payload: Mapping[str, Any]) -> None:
        tenant_id = UUID(str(payload["tenant_id"]))
        document_id = UUID(str(payload["document_id"]))
        async with self._uow_factory(Scope.tenant(tenant_id), read_only=True) as uow:
            doc = await uow.documents.get(document_id)
            if doc is None or doc.status is not DocumentStatus.PENDING:
                return
            tenant = await uow.tenants.get(tenant_id)
            letterhead = await uow.documents.letterhead()
        school_name = tenant.name if tenant else ""
        try:
            header = await self._header(school_name, letterhead)
            page = build(doc.kind, doc.content, header, reference=str(doc.id)[:8].upper())
            pdf = await asyncio.to_thread(self._renderer.render, page)
            await self._store.put(doc.storage_key, pdf, content_type="application/pdf")
        except Exception as exc:
            await self._failed(tenant_id, document_id, exc)
            raise
        async with self._uow_factory(Scope.tenant(tenant_id)) as uow:
            current = await uow.documents.get(document_id, for_update=True)
            if current is None or current.status is not DocumentStatus.PENDING:
                return
            current.mark_ready(
                size_bytes=len(pdf), sha256=hashlib.sha256(pdf).hexdigest(), now=self._clock.now()
            )
            await uow.documents.save(current)
            await uow.commit()  # audit: not needed. The request was audited; this is the worker.
        _log.info("documents.ready", kind=doc.kind.value, bytes=len(pdf))

    async def _header(self, school_name: str, letterhead: Letterhead | None) -> PrintHeader:
        if letterhead is None:
            return PrintHeader(school_name=school_name)
        lines = [x for x in (letterhead.address,) if x]
        contact = " · ".join(
            x for x in (letterhead.phone, letterhead.email, letterhead.website) if x
        )
        if contact:
            lines.append(contact)
        crest = None
        if letterhead.crest_key:
            try:
                crest = await self._store.get(letterhead.crest_key)
            except NotFound:
                _log.warning("documents.crest_missing")
            else:
                if hashlib.sha256(crest).hexdigest() != letterhead.crest_sha256:
                    _log.warning("documents.crest_mismatch")
                    crest = None
        return PrintHeader(
            school_name=school_name, lines=tuple(lines), motto=letterhead.motto, crest=crest
        )

    async def _failed(self, tenant_id: UUID, document_id: UUID, exc: Exception) -> None:
        _log.exception("documents.render_failed", document_id=str(document_id))
        async with self._uow_factory(Scope.tenant(tenant_id)) as uow:
            doc: Document | None = await uow.documents.get(document_id, for_update=True)
            if doc is None or doc.status is not DocumentStatus.PENDING:
                return
            doc.note_failure(f"{type(exc).__name__}: {exc}")
            await uow.documents.save(doc)
            # audit: not needed. Worker bookkeeping; the request itself was audited.
            await uow.commit()
