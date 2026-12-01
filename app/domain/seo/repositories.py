"""Repository port for the public website's search and social metadata."""

from __future__ import annotations

from typing import Protocol
from uuid import UUID

from app.domain.seo.seo import PageSeo, SeoApp, SiteSettings


class SeoRepository(Protocol):
    async def get_site(self, *, for_update: bool = False) -> SiteSettings | None: ...

    async def save_site(self, site: SiteSettings) -> None:
        """Insert the one settings record, or replace it."""
        ...

    async def list_pages(self) -> list[PageSeo]:
        """Every page, ordered by app and path."""
        ...

    async def get_page(self, page_id: UUID, *, for_update: bool = False) -> PageSeo | None: ...

    async def path_taken(self, app: SeoApp, path: str) -> bool: ...

    async def count_pages(self) -> int: ...

    async def add_page(self, page: PageSeo) -> None: ...

    async def save_page(self, page: PageSeo) -> None: ...

    async def delete_page(self, page_id: UUID) -> None: ...
