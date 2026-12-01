from __future__ import annotations

from datetime import datetime
from typing import Protocol
from uuid import UUID

from app.domain.documents.document import Document, Letterhead


class DocumentRepository(Protocol):
    async def add(self, document: Document) -> None: ...

    async def get(self, document_id: UUID, *, for_update: bool = False) -> Document | None: ...

    async def reusable(
        self, requested_by: UUID, fingerprint: str, now: datetime
    ) -> Document | None:
        """The requester's newest pending or ready copy of the same content that hasn't expired."""
        ...

    async def save(self, document: Document) -> None: ...

    async def expired(self, now: datetime, limit: int) -> list[Document]: ...

    async def delete(self, document_id: UUID) -> None: ...

    async def letterhead(self) -> Letterhead | None: ...

    async def save_letterhead(self, letterhead: Letterhead) -> None: ...
