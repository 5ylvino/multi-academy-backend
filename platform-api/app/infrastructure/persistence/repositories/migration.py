from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.persistence.models.migration import LegacyIdRow
from app.infrastructure.persistence.repositories.scope_state import ScopeState

_CHUNK = 1000


class SqlLegacyIdRepository:
    def __init__(self, session: AsyncSession, scope: ScopeState) -> None:
        self._s = session
        self._scope = scope

    @property
    def _tid(self) -> UUID:
        if self._scope.tenant_id is None:
            raise RuntimeError("The legacy id map needs a tenant scope.")
        return self._scope.tenant_id

    async def known(self, kind: str) -> dict[str, UUID]:
        rows = await self._s.execute(
            select(LegacyIdRow.legacy_id, LegacyIdRow.new_id).where(
                LegacyIdRow.tenant_id == self._tid, LegacyIdRow.kind == kind
            )
        )
        return {str(legacy): new for legacy, new in rows.all()}

    async def remember(self, kind: str, pairs: dict[str, UUID], now: datetime) -> None:
        items = list(pairs.items())
        for start in range(0, len(items), _CHUNK):
            chunk = items[start : start + _CHUNK]
            await self._s.execute(
                pg_insert(LegacyIdRow)
                .values(
                    [
                        {
                            "tenant_id": self._tid,
                            "kind": kind,
                            "legacy_id": legacy,
                            "new_id": new,
                            "imported_at": now,
                        }
                        for legacy, new in chunk
                    ]
                )
                .on_conflict_do_nothing()
            )
