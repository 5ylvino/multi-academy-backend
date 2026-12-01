from __future__ import annotations

from datetime import datetime
from typing import Protocol
from uuid import UUID


class LegacyIdRepository(Protocol):
    """Old ids and the new ids they became, per kind of record (tenant-scoped)."""

    async def known(self, kind: str) -> dict[str, UUID]: ...

    async def remember(self, kind: str, pairs: dict[str, UUID], now: datetime) -> None: ...
