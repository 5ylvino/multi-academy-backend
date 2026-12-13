"""App update persistence. Platform-level: updates are the same for every school."""

from __future__ import annotations

from typing import Protocol
from uuid import UUID

from app.domain.app_updates.updates import AppUpdate, UpdateAsset, UpdatePlatform


class AppUpdateRepository(Protocol):
    async def latest(self, runtime_version: str, platform: UpdatePlatform) -> AppUpdate | None:
        """The newest update or rollback for this runtime version and platform."""
        ...

    async def history(self, platform: UpdatePlatform | None, *, limit: int) -> list[AppUpdate]: ...

    async def exists(self, update_id: UUID) -> bool: ...

    async def add(self, update: AppUpdate) -> None: ...

    async def asset(self, hex_hash: str) -> UpdateAsset | None: ...

    async def missing_assets(self, hex_hashes: list[str]) -> list[str]: ...

    async def add_asset(self, asset: UpdateAsset) -> None:
        """Record an asset whose bytes are stored; a second upload of the same bytes is a no-op."""
        ...
