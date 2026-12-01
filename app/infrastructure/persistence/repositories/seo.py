from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.seo.seo import (
    ChangeFrequency,
    FaqItem,
    Organization,
    PageContent,
    PageSeo,
    RobotsRule,
    SeoApp,
    SiteSettings,
    TwitterCard,
)
from app.infrastructure.persistence.models.seo import SeoPageRow, SeoSiteRow

_SITE_ID = 1


def _site_to_domain(r: SeoSiteRow) -> SiteSettings:
    org: dict[str, Any] = r.organization or {}
    return SiteSettings(
        site_name=r.site_name,
        short_name=r.short_name,
        tagline=r.tagline,
        default_description=r.default_description,
        default_keywords=tuple(r.default_keywords or ()),
        locale=r.locale,
        twitter_site=r.twitter_site,
        default_og_image_url=r.default_og_image_url,
        default_og_image_alt=r.default_og_image_alt,
        organization=Organization(
            name=str(org.get("name", "")),
            legal_name=str(org.get("legal_name", "")),
            logo_url=str(org.get("logo_url", "")),
            email=str(org.get("email", "")),
            phone=str(org.get("phone", "")),
            same_as=tuple(org.get("same_as") or ()),
        ),
        application_category=r.application_category,
        operating_system=r.operating_system,
        indexing_enabled=r.indexing_enabled,
        robots_rules=tuple(
            RobotsRule(
                user_agent=str(rule["user_agent"]),
                allow=tuple(rule.get("allow") or ()),
                disallow=tuple(rule.get("disallow") or ()),
            )
            for rule in (r.robots_rules or ())
        ),
        google_site_verification=r.google_site_verification,
        bing_site_verification=r.bing_site_verification,
        version=r.version,
        updated_at=r.updated_at,
        updated_by=r.updated_by,
    )


def _site_values(s: SiteSettings) -> dict[str, Any]:
    o = s.organization
    return {
        "site_name": s.site_name,
        "short_name": s.short_name,
        "tagline": s.tagline,
        "default_description": s.default_description,
        "default_keywords": list(s.default_keywords),
        "locale": s.locale,
        "twitter_site": s.twitter_site,
        "default_og_image_url": s.default_og_image_url,
        "default_og_image_alt": s.default_og_image_alt,
        "organization": {
            "name": o.name,
            "legal_name": o.legal_name,
            "logo_url": o.logo_url,
            "email": o.email,
            "phone": o.phone,
            "same_as": list(o.same_as),
        },
        "application_category": s.application_category,
        "operating_system": s.operating_system,
        "indexing_enabled": s.indexing_enabled,
        "robots_rules": [
            {"user_agent": r.user_agent, "allow": list(r.allow), "disallow": list(r.disallow)}
            for r in s.robots_rules
        ],
        "google_site_verification": s.google_site_verification,
        "bing_site_verification": s.bing_site_verification,
        "version": s.version,
        "updated_at": s.updated_at,
        "updated_by": s.updated_by,
    }


def _page_to_domain(r: SeoPageRow) -> PageSeo:
    return PageSeo(
        id=r.id,
        app=SeoApp(r.app),
        path=r.path,
        content=PageContent(
            title=r.title,
            description=r.description,
            keywords=tuple(r.keywords or ()),
            canonical_url=r.canonical_url,
            og_title=r.og_title,
            og_description=r.og_description,
            og_image_url=r.og_image_url,
            og_image_alt=r.og_image_alt,
            twitter_card=TwitterCard(r.twitter_card),
            twitter_title=r.twitter_title,
            twitter_description=r.twitter_description,
            index=r.index,
            follow=r.follow,
            in_sitemap=r.in_sitemap,
            change_frequency=ChangeFrequency(r.change_frequency),
            priority_tenths=r.priority_tenths,
            faq=tuple(
                FaqItem(question=str(f["question"]), answer=str(f["answer"])) for f in (r.faq or ())
            ),
        ),
        version=r.version,
        created_at=r.created_at,
        updated_at=r.updated_at,
        updated_by=r.updated_by,
    )


def _content_values(c: PageContent) -> dict[str, Any]:
    return {
        "title": c.title,
        "description": c.description,
        "keywords": list(c.keywords),
        "canonical_url": c.canonical_url,
        "og_title": c.og_title,
        "og_description": c.og_description,
        "og_image_url": c.og_image_url,
        "og_image_alt": c.og_image_alt,
        "twitter_card": c.twitter_card.value,
        "twitter_title": c.twitter_title,
        "twitter_description": c.twitter_description,
        "index": c.index,
        "follow": c.follow,
        "in_sitemap": c.in_sitemap,
        "change_frequency": c.change_frequency.value,
        "priority_tenths": c.priority_tenths,
        "faq": [{"question": f.question, "answer": f.answer} for f in c.faq],
    }


class SqlSeoRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def get_site(self, *, for_update: bool = False) -> SiteSettings | None:
        stmt = select(SeoSiteRow).where(SeoSiteRow.id == _SITE_ID)
        if for_update:
            stmt = stmt.with_for_update()
        row = await self._s.scalar(stmt)
        return _site_to_domain(row) if row else None

    async def save_site(self, site: SiteSettings) -> None:
        values = _site_values(site)
        stmt = pg_insert(SeoSiteRow).values(id=_SITE_ID, **values)
        await self._s.execute(
            stmt.on_conflict_do_update(index_elements=[SeoSiteRow.id], set_=values)
        )

    async def list_pages(self) -> list[PageSeo]:
        rows = (
            await self._s.scalars(
                select(SeoPageRow).order_by(SeoPageRow.app.desc(), SeoPageRow.path)
            )
        ).all()
        return [_page_to_domain(r) for r in rows]

    async def get_page(self, page_id: UUID, *, for_update: bool = False) -> PageSeo | None:
        stmt = select(SeoPageRow).where(SeoPageRow.id == page_id)
        if for_update:
            stmt = stmt.with_for_update()
        row = await self._s.scalar(stmt)
        return _page_to_domain(row) if row else None

    async def path_taken(self, app: SeoApp, path: str) -> bool:
        found = await self._s.scalar(
            select(SeoPageRow.id).where(SeoPageRow.app == app.value, SeoPageRow.path == path)
        )
        return found is not None

    async def count_pages(self) -> int:
        return int(await self._s.scalar(select(func.count()).select_from(SeoPageRow)) or 0)

    async def add_page(self, page: PageSeo) -> None:
        await self._s.execute(
            insert(SeoPageRow).values(
                id=page.id,
                app=page.app.value,
                path=page.path,
                version=page.version,
                created_at=page.created_at,
                updated_at=page.updated_at,
                updated_by=page.updated_by,
                **_content_values(page.content),
            )
        )

    async def save_page(self, page: PageSeo) -> None:
        await self._s.execute(
            update(SeoPageRow)
            .where(SeoPageRow.id == page.id)
            .values(
                version=page.version,
                updated_at=page.updated_at,
                updated_by=page.updated_by,
                **_content_values(page.content),
            )
            .execution_options(synchronize_session=False)
        )

    async def delete_page(self, page_id: UUID) -> None:
        await self._s.execute(
            delete(SeoPageRow)
            .where(SeoPageRow.id == page_id)
            .execution_options(synchronize_session=False)
        )
