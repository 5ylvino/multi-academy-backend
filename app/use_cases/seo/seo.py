"""Search and social metadata for the school app's public pages.

Each public page of the school app (``/register`` and ``/sign-in``) has its own read,
``GetSchoolAppPage``, which answers the page's data plus an ``seo`` block: the meta title and
description, canonical address, social image, whether to keep it out of search engines, and its
schema.org structured data, all resolved on the server. ``ListSchoolAppPages`` gives what the
school app's robots.txt and sitemap need. Both need no account, are cached in Redis for five
minutes and dropped from the cache on every change, and carry ETags. If Redis is down the answer
comes from the database; if the settings row were ever missing the defaults still apply.

Owner-console staff read the raw settings with ``seo:read`` and change them with ``seo:write``.
Every change is audited and guarded by a version number, so two editors can't overwrite each
other without noticing.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from app.domain.identity.roles import Realm
from app.domain.seo.seo import (
    SCHOOL_APP_PAGES,
    Organization,
    PageContent,
    PageSeo,
    SeoApp,
    SiteSettings,
    default_site,
)
from app.domain.shared.errors import Conflict, NotFound
from app.domain.shared.ids import new_id
from app.use_cases.shared import audit, cache_keys
from app.use_cases.shared.ports import Cache, Clock, Scope, UnitOfWorkFactory
from app.use_cases.shared.principal import Principal

#: The public answers are cheap to build, but they are read on every render of those pages.
PUBLIC_TTL_SECONDS = 300


# ---- views ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class OrganizationView:
    name: str
    legal_name: str
    logo_url: str
    email: str
    phone: str
    same_as: list[str]

    @classmethod
    def of(cls, o: Organization) -> OrganizationView:
        return cls(
            name=o.name,
            legal_name=o.legal_name,
            logo_url=o.logo_url,
            email=o.email,
            phone=o.phone,
            same_as=list(o.same_as),
        )


@dataclass(frozen=True, slots=True)
class SiteView:
    site_name: str
    short_name: str
    tagline: str
    default_description: str
    default_keywords: list[str]
    locale: str
    twitter_site: str
    default_og_image_url: str
    default_og_image_alt: str
    organization: OrganizationView
    application_category: str
    operating_system: str
    indexing_enabled: bool
    google_site_verification: str
    bing_site_verification: str
    version: int
    updated_at: datetime | None
    updated_by: UUID | None

    @classmethod
    def of(cls, s: SiteSettings) -> SiteView:
        return cls(
            site_name=s.site_name,
            short_name=s.short_name,
            tagline=s.tagline,
            default_description=s.default_description,
            default_keywords=list(s.default_keywords),
            locale=s.locale,
            twitter_site=s.twitter_site,
            default_og_image_url=s.default_og_image_url,
            default_og_image_alt=s.default_og_image_alt,
            organization=OrganizationView.of(s.organization),
            application_category=s.application_category,
            operating_system=s.operating_system,
            indexing_enabled=s.indexing_enabled,
            google_site_verification=s.google_site_verification,
            bing_site_verification=s.bing_site_verification,
            version=s.version,
            updated_at=s.updated_at,
            updated_by=s.updated_by,
        )


@dataclass(frozen=True, slots=True)
class PageView:
    id: UUID
    app: str
    path: str
    title: str
    description: str
    keywords: list[str]
    canonical_url: str
    og_title: str
    og_description: str
    og_image_url: str
    og_image_alt: str
    twitter_card: str
    twitter_title: str
    twitter_description: str
    index: bool
    follow: bool
    in_sitemap: bool
    change_frequency: str
    priority: float
    version: int
    created_at: datetime
    updated_at: datetime
    updated_by: UUID | None

    @classmethod
    def of(cls, p: PageSeo) -> PageView:
        c = p.content
        return cls(
            id=p.id,
            app=p.app.value,
            path=p.path,
            title=c.title,
            description=c.description,
            keywords=list(c.keywords),
            canonical_url=c.canonical_url,
            og_title=c.og_title,
            og_description=c.og_description,
            og_image_url=c.og_image_url,
            og_image_alt=c.og_image_alt,
            twitter_card=c.twitter_card.value,
            twitter_title=c.twitter_title,
            twitter_description=c.twitter_description,
            index=c.index,
            follow=c.follow,
            in_sitemap=c.in_sitemap,
            change_frequency=c.change_frequency.value,
            priority=c.priority,
            version=p.version,
            created_at=p.created_at,
            updated_at=p.updated_at,
            updated_by=p.updated_by,
        )


@dataclass(frozen=True, slots=True)
class SeoSettingsView:
    site: SiteView
    pages: list[PageView]


def _audit_shape(view: SiteView | PageView) -> dict[str, Any]:
    """The fields an editor changes, JSON-ready, for the trail's field-level difference."""
    data = json.loads(json.dumps(_plain(view), default=str))
    for key in ("version", "created_at", "updated_at", "updated_by", "id"):
        data.pop(key, None)
    return dict(data)


def _plain(value: Any) -> Any:
    if hasattr(value, "__dataclass_fields__"):
        return {k: _plain(getattr(value, k)) for k in value.__dataclass_fields__}
    if isinstance(value, list | tuple):
        return [_plain(v) for v in value]
    return value


# ---- the public answers ---------------------------------------------------------------------


def _iso(at: datetime | None) -> str | None:
    return at.isoformat() if at else None


def _absolute(value: str, base: str) -> str:
    """A path on the school app (``/og.png``) made absolute; full addresses are kept."""
    return f"{base}{value}" if value.startswith("/") else value


def _language(locale: str) -> str:
    """``en_NG`` as a BCP 47 tag, ``en-NG``."""
    return locale.replace("_", "-")


def structured_data(
    site: SiteSettings, page: PageSeo, *, base: str, title: str, description: str, url: str
) -> dict[str, Any]:
    """schema.org JSON-LD for one page: the company, the school app, and the page itself.

    Built only from validated settings, so an editor can't publish broken or unsafe markup.
    """
    org = site.organization
    organization: dict[str, Any] = {"@type": "Organization", "@id": f"{base}/#organization"}
    organization["name"] = org.name
    if org.legal_name:
        organization["legalName"] = org.legal_name
    if org.logo_url:
        organization["logo"] = _absolute(org.logo_url, base)
    if org.email:
        organization["email"] = org.email
    if org.phone:
        organization["telephone"] = org.phone
    if org.same_as:
        organization["sameAs"] = list(org.same_as)
    application = {
        "@type": "SoftwareApplication",
        "@id": f"{base}/#app",
        "name": site.short_name,
        "alternateName": site.site_name,
        "applicationCategory": site.application_category,
        "operatingSystem": site.operating_system,
        "url": base,
        "installUrl": f"{base}{SCHOOL_APP_PAGES['register']}",
        "description": site.default_description,
        "publisher": {"@id": f"{base}/#organization"},
    }
    web_page = {
        "@type": "WebPage",
        "@id": f"{url}#webpage",
        "url": url,
        "name": title,
        "description": description,
        "inLanguage": _language(site.locale),
        "about": {"@id": f"{base}/#app"},
        "publisher": {"@id": f"{base}/#organization"},
    }
    if page.updated_at:
        web_page["dateModified"] = page.updated_at.isoformat()
    return {"@context": "https://schema.org", "@graph": [organization, application, web_page]}


def seo_block(site: SiteSettings, page: PageSeo, *, base: str) -> dict[str, Any]:
    """The page's search and social metadata with every fallback applied."""
    c = page.content
    description = c.description or site.default_description
    og_title = c.og_title or c.title
    og_description = c.og_description or description
    url = _absolute(c.canonical_url, base) if c.canonical_url else f"{base}{page.path}"
    image = c.og_image_url or site.default_og_image_url
    index = c.index and site.indexing_enabled
    return {
        "metaTitle": c.title,
        "metaDescription": description,
        "keywords": list(c.keywords or site.default_keywords),
        "canonicalUrl": url,
        "ogTitle": og_title,
        "ogDescription": og_description,
        "ogImage": _absolute(image, base) if image else None,
        "ogImageAlt": c.og_image_alt or site.default_og_image_alt or og_title,
        "ogSiteName": site.site_name,
        "ogLocale": site.locale,
        "twitterCard": c.twitter_card.value,
        "twitterTitle": c.twitter_title or og_title,
        "twitterDescription": c.twitter_description or og_description,
        "twitterSite": site.twitter_site or None,
        "noIndex": not index,
        "noFollow": not (c.follow and site.indexing_enabled),
        "verification": {
            "google": site.google_site_verification or None,
            "bing": site.bing_site_verification or None,
        },
        "schema": structured_data(
            site, page, base=base, title=c.title, description=description, url=url
        ),
        "updatedAt": _iso(page.updated_at),
    }


def page_body(site: SiteSettings, page: PageSeo, *, base: str, trial_days: int) -> dict[str, Any]:
    data: dict[str, Any] = {"slug": page.slug, "path": page.path, "url": f"{base}{page.path}"}
    if page.slug == "register":
        data["trialDays"] = trial_days
    return {"data": data, "seo": seo_block(site, page, base=base)}


def index_body(site: SiteSettings, pages: Sequence[PageSeo], *, base: str) -> dict[str, Any]:
    """What the school app's robots.txt and sitemap are built from."""
    listed = []
    for page in sorted(pages, key=lambda p: p.path):
        c = page.content
        index = c.index and site.indexing_enabled
        listed.append(
            {
                "slug": page.slug,
                "path": page.path,
                "url": f"{base}{page.path}",
                "noIndex": not index,
                "inSitemap": c.in_sitemap and index,
                "changeFrequency": c.change_frequency.value,
                "priority": c.priority,
                "updatedAt": _iso(page.updated_at),
            }
        )
    return {
        "data": {
            "baseUrl": base,
            "indexingEnabled": site.indexing_enabled,
            "pages": listed,
        }
    }


def etag_for(body: dict[str, Any]) -> str:
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()[:32]


@dataclass(frozen=True, slots=True)
class PublicAnswer:
    body: dict[str, Any]
    etag: str


class _SchoolAppPublic:
    """Builds every public answer at once and caches them together, so one save drops all."""

    def __init__(
        self, *, uow_factory: UnitOfWorkFactory, cache: Cache, base_url: str, trial_days: int
    ) -> None:
        self._uow_factory = uow_factory
        self._cache = cache
        self._base = base_url.rstrip("/")
        self._trial_days = trial_days

    async def _answers(self) -> dict[str, Any]:
        cached = await self._cache.get_json(cache_keys.SEO_PUBLIC)
        if isinstance(cached, dict) and isinstance(cached.get("index"), dict):
            return cached
        async with self._uow_factory(Scope.registry(), read_only=True) as uow:
            site = await uow.seo.get_site() or default_site()
            pages = [p for p in await uow.seo.list_pages() if p.app is SeoApp.SCHOOL_APP]
        answers: dict[str, Any] = {"pages": {}, "index": {}}
        for page in pages:
            body = page_body(site, page, base=self._base, trial_days=self._trial_days)
            answers["pages"][page.slug] = {"body": body, "etag": etag_for(body)}
        body = index_body(site, pages, base=self._base)
        answers["index"] = {"body": body, "etag": etag_for(body)}
        await self._cache.set_json(cache_keys.SEO_PUBLIC, answers, PUBLIC_TTL_SECONDS)
        return answers


class GetSchoolAppPage(_SchoolAppPublic):
    async def __call__(self, slug: str) -> PublicAnswer:
        found = (await self._answers())["pages"].get(slug)
        if not isinstance(found, dict):
            # Not a public page, or the console removed its settings: it stays out of search.
            raise NotFound("No search settings for that page.")
        return PublicAnswer(body=found["body"], etag=found["etag"])


class ListSchoolAppPages(_SchoolAppPublic):
    async def __call__(self) -> PublicAnswer:
        found = (await self._answers())["index"]
        return PublicAnswer(body=found["body"], etag=found["etag"])


# ---- owner console -------------------------------------------------------------------------


class GetSeoSettings:
    def __init__(self, *, uow_factory: UnitOfWorkFactory) -> None:
        self._uow_factory = uow_factory

    async def __call__(self, actor: Principal) -> SeoSettingsView:
        actor.require_realm(Realm.PLATFORM)
        actor.require("seo:read")
        async with self._uow_factory(Scope.platform_wide(), read_only=True) as uow:
            site = await uow.seo.get_site() or default_site()
            pages = await uow.seo.list_pages()
        return SeoSettingsView(site=SiteView.of(site), pages=[PageView.of(p) for p in pages])


@dataclass(frozen=True, slots=True)
class OrganizationInput:
    name: str
    legal_name: str
    logo_url: str
    email: str
    phone: str
    same_as: Sequence[str]


@dataclass(frozen=True, slots=True)
class UpdateSiteSeoCommand:
    version: int
    site_name: str
    short_name: str
    tagline: str
    default_description: str
    default_keywords: Sequence[str]
    locale: str
    twitter_site: str
    default_og_image_url: str
    default_og_image_alt: str
    organization: OrganizationInput
    application_category: str
    operating_system: str
    indexing_enabled: bool
    google_site_verification: str
    bing_site_verification: str


class UpdateSiteSeo:
    def __init__(self, *, uow_factory: UnitOfWorkFactory, cache: Cache, clock: Clock) -> None:
        self._uow_factory = uow_factory
        self._cache = cache
        self._clock = clock

    async def __call__(self, actor: Principal, cmd: UpdateSiteSeoCommand) -> SiteView:
        actor.require_realm(Realm.PLATFORM)
        actor.require("seo:write")
        o = cmd.organization
        changed = SiteSettings.build(
            site_name=cmd.site_name,
            short_name=cmd.short_name,
            tagline=cmd.tagline,
            default_description=cmd.default_description,
            default_keywords=cmd.default_keywords,
            locale=cmd.locale,
            twitter_site=cmd.twitter_site,
            default_og_image_url=cmd.default_og_image_url,
            default_og_image_alt=cmd.default_og_image_alt,
            organization=Organization.of(
                name=o.name,
                legal_name=o.legal_name,
                logo_url=o.logo_url,
                email=o.email,
                phone=o.phone,
                same_as=o.same_as,
            ),
            application_category=cmd.application_category,
            operating_system=cmd.operating_system,
            indexing_enabled=cmd.indexing_enabled,
            google_site_verification=cmd.google_site_verification,
            bing_site_verification=cmd.bing_site_verification,
        )
        async with self._uow_factory(Scope.platform_wide()) as uow:
            before = await uow.seo.get_site(for_update=True) or default_site()
            after = before.revise(
                changed,
                expected_version=cmd.version,
                actor_id=actor.user_id,
                now=self._clock.now(),
            )
            await uow.seo.save_site(after)
            uow.audit(
                audit.by(
                    actor,
                    "seo.site_updated",
                    target_type="seo_site",
                    target_id="site",
                    tenant_id=None,
                    changes=audit.changes(
                        _audit_shape(SiteView.of(before)), _audit_shape(SiteView.of(after))
                    ),
                )
            )
            await uow.commit()
        await self._cache.delete(cache_keys.SEO_PUBLIC)
        return SiteView.of(after)


@dataclass(frozen=True, slots=True)
class PageContentInput:
    title: str
    description: str
    keywords: Sequence[str]
    canonical_url: str
    og_title: str
    og_description: str
    og_image_url: str
    og_image_alt: str
    twitter_card: str
    twitter_title: str
    twitter_description: str
    index: bool
    follow: bool
    in_sitemap: bool
    change_frequency: str
    priority: float

    def build(self) -> PageContent:
        return PageContent.build(
            title=self.title,
            description=self.description,
            keywords_=self.keywords,
            canonical_url=self.canonical_url,
            og_title=self.og_title,
            og_description=self.og_description,
            og_image_url=self.og_image_url,
            og_image_alt=self.og_image_alt,
            twitter_card=self.twitter_card,
            twitter_title=self.twitter_title,
            twitter_description=self.twitter_description,
            index=self.index,
            follow=self.follow,
            in_sitemap=self.in_sitemap,
            change_frequency=self.change_frequency,
            priority=self.priority,
        )


@dataclass(frozen=True, slots=True)
class CreateSeoPageCommand:
    path: str
    content: PageContentInput


class CreateSeoPage:
    def __init__(self, *, uow_factory: UnitOfWorkFactory, cache: Cache, clock: Clock) -> None:
        self._uow_factory = uow_factory
        self._cache = cache
        self._clock = clock

    async def __call__(self, actor: Principal, cmd: CreateSeoPageCommand) -> PageView:
        actor.require_realm(Realm.PLATFORM)
        actor.require("seo:write")
        page = PageSeo.create(
            id=new_id(),
            path=cmd.path,
            content=cmd.content.build(),
            actor_id=actor.user_id,
            now=self._clock.now(),
        )
        async with self._uow_factory(Scope.platform_wide()) as uow:
            if await uow.seo.path_taken(page.app, page.path):
                raise Conflict(
                    "That page already has its settings. Open it from the list instead.",
                    code="seo_page_exists",
                    details={"field": "path"},
                )
            await uow.seo.add_page(page)
            uow.audit(
                audit.by(
                    actor,
                    "seo.page_created",
                    target_type="seo_page",
                    target_id=page.id,
                    tenant_id=None,
                    app=page.app.value,
                    path=page.path,
                )
            )
            await uow.commit()
        await self._cache.delete(cache_keys.SEO_PUBLIC)
        return PageView.of(page)


@dataclass(frozen=True, slots=True)
class UpdateSeoPageCommand:
    page_id: UUID
    version: int
    content: PageContentInput


class UpdateSeoPage:
    def __init__(self, *, uow_factory: UnitOfWorkFactory, cache: Cache, clock: Clock) -> None:
        self._uow_factory = uow_factory
        self._cache = cache
        self._clock = clock

    async def __call__(self, actor: Principal, cmd: UpdateSeoPageCommand) -> PageView:
        actor.require_realm(Realm.PLATFORM)
        actor.require("seo:write")
        content = cmd.content.build()
        async with self._uow_factory(Scope.platform_wide()) as uow:
            before = await uow.seo.get_page(cmd.page_id, for_update=True)
            if before is None:
                raise NotFound("Page not found.")
            after = before.revise(
                content,
                expected_version=cmd.version,
                actor_id=actor.user_id,
                now=self._clock.now(),
            )
            await uow.seo.save_page(after)
            uow.audit(
                audit.by(
                    actor,
                    "seo.page_updated",
                    target_type="seo_page",
                    target_id=after.id,
                    tenant_id=None,
                    app=after.app.value,
                    path=after.path,
                    changes=audit.changes(
                        _audit_shape(PageView.of(before)), _audit_shape(PageView.of(after))
                    ),
                )
            )
            await uow.commit()
        await self._cache.delete(cache_keys.SEO_PUBLIC)
        return PageView.of(after)


class DeleteSeoPage:
    def __init__(self, *, uow_factory: UnitOfWorkFactory, cache: Cache) -> None:
        self._uow_factory = uow_factory
        self._cache = cache

    async def __call__(self, actor: Principal, page_id: UUID, *, version: int) -> None:
        actor.require_realm(Realm.PLATFORM)
        actor.require("seo:write")
        async with self._uow_factory(Scope.platform_wide()) as uow:
            page = await uow.seo.get_page(page_id, for_update=True)
            if page is None:
                raise NotFound("Page not found.")
            page.ensure_deletable(expected_version=version)
            await uow.seo.delete_page(page.id)
            uow.audit(
                audit.by(
                    actor,
                    "seo.page_deleted",
                    target_type="seo_page",
                    target_id=page.id,
                    tenant_id=None,
                    app=page.app.value,
                    path=page.path,
                    snapshot=_audit_shape(PageView.of(page)),
                )
            )
            await uow.commit()
        await self._cache.delete(cache_keys.SEO_PUBLIC)
