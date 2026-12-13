"""Published app updates and their assets."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.app_updates.updates import (
    AppUpdate,
    UpdateAsset,
    UpdateKind,
    UpdatePlatform,
)
from app.infrastructure.persistence.models.app_updates import AppUpdateAssetRow, AppUpdateRow


def _update(r: AppUpdateRow) -> AppUpdate:
    return AppUpdate(
        id=r.id,
        runtime_version=r.runtime_version,
        platform=UpdatePlatform(r.platform),
        kind=UpdateKind(r.kind),
        body=r.body,
        signature=r.signature,
        message=r.message,
        created_at=r.created_at,
    )


class SqlAppUpdateRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def latest(self, runtime_version: str, platform: UpdatePlatform) -> AppUpdate | None:
        u = AppUpdateRow
        row = await self._s.scalar(
            select(u)
            .where(u.runtime_version == runtime_version, u.platform == platform.value)
            .order_by(u.created_at.desc(), u.id.desc())
            .limit(1)
        )
        return _update(row) if row else None

    async def history(self, platform: UpdatePlatform | None, *, limit: int) -> list[AppUpdate]:
        u = AppUpdateRow
        stmt = select(u).order_by(u.created_at.desc(), u.id.desc()).limit(limit)
        if platform is not None:
            stmt = stmt.where(u.platform == platform.value)
        return [_update(r) for r in await self._s.scalars(stmt)]

    async def exists(self, update_id: UUID) -> bool:
        return await self._s.get(AppUpdateRow, update_id) is not None

    async def add(self, update: AppUpdate) -> None:
        self._s.add(
            AppUpdateRow(
                id=update.id,
                runtime_version=update.runtime_version,
                platform=update.platform.value,
                kind=update.kind.value,
                body=update.body,
                signature=update.signature,
                message=update.message,
                created_at=update.created_at,
            )
        )
        await self._s.flush()

    async def asset(self, hex_hash: str) -> UpdateAsset | None:
        row = await self._s.get(AppUpdateAssetRow, hex_hash)
        if row is None:
            return None
        return UpdateAsset(hex_hash=row.hash, content_type=row.content_type, size=row.size)

    async def missing_assets(self, hex_hashes: list[str]) -> list[str]:
        if not hex_hashes:
            return []
        a = AppUpdateAssetRow
        found = set(await self._s.scalars(select(a.hash).where(a.hash.in_(hex_hashes))))
        return [h for h in dict.fromkeys(hex_hashes) if h not in found]

    async def add_asset(self, asset: UpdateAsset) -> None:
        await self._s.execute(
            pg_insert(AppUpdateAssetRow)
            .values(
                hash=asset.hex_hash,
                content_type=asset.content_type,
                size=asset.size,
                created_at=datetime.now(UTC),
            )
            .on_conflict_do_nothing(index_elements=[AppUpdateAssetRow.hash])
        )
