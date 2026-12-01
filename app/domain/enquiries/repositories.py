"""Repository port for enquiries."""

from __future__ import annotations

from typing import Protocol
from uuid import UUID

from app.domain.enquiries.enquiry import Enquiry, EnquiryKind, EnquiryStatus
from app.domain.shared.value_objects import Page


class EnquiryRepository(Protocol):
    async def next_number(self) -> int: ...

    async def add(self, enquiry: Enquiry) -> None: ...

    async def get(self, enquiry_id: UUID, *, for_update: bool = False) -> Enquiry | None: ...

    async def save(self, enquiry: Enquiry) -> None: ...

    async def list(
        self,
        *,
        status: EnquiryStatus | None,
        kind: EnquiryKind | None,
        search: str | None,
        cursor: str | None,
        limit: int,
    ) -> Page[Enquiry]: ...

    async def count_by_status(self) -> dict[str, int]: ...
