from __future__ import annotations

from typing import Protocol
from uuid import UUID

from app.domain.consent.slips import Answer, Reply, Slip, SlipStatus
from app.domain.shared.value_objects import Page


class ConsentRepository(Protocol):
    async def add_slip(self, slip: Slip) -> None: ...

    async def get_slip(self, slip_id: UUID, *, for_update: bool = False) -> Slip | None: ...

    async def save_slip(self, slip: Slip) -> None: ...

    async def list_slips(
        self,
        *,
        levels: frozenset[str] | None,
        status: SlipStatus | None,
        cursor: str | None,
        limit: int,
    ) -> Page[Slip]: ...

    async def add_replies(self, replies: list[Reply]) -> None: ...

    async def replies(self, slip_id: UUID) -> list[Reply]: ...

    async def get_reply(
        self, slip_id: UUID, student_id: UUID, *, for_update: bool = False
    ) -> Reply | None: ...

    async def save_reply(self, reply: Reply) -> None: ...

    async def tally(self, slip_ids: list[UUID]) -> dict[UUID, dict[Answer, int]]: ...

    async def slips_for_students(
        self, student_ids: set[UUID], limit: int
    ) -> list[tuple[Slip, Reply]]:
        """Sent slips that ask about these students, newest first, with each student's reply."""
        ...
