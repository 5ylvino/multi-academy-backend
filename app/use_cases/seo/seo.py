"""Search and social metadata for the public website.

The public site reads one document (``GetPublicSeo``) with every page's resolved metadata, the
site's structured data and its robots rules. It needs no account, is cached in Redis for five
minutes and dropped from the cache on every change, and carries an ETag so the website and CDNs
can revalidate cheaply. If Redis is down the document comes from the database; if the settings
row were ever missing the public site still gets the defaults it shipped with.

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
    HOME_PATH,
    PAGES_MAX,
    FaqItem,
    Organization,
    PageContent,
    PageSeo,
    RobotsRule,
    SiteSettings,
    default_home_content,
    default_site,
    seo_app,
)
from app.domain.shared.errors import Conflict, NotFound, ValidationFailed
from app.domain.shared.ids import new_id
from app.use_cases.shared import audit, cache_keys
from app.use_cases.shared.ports import Cache, Clock, Scope, UnitOfWorkFactory
from app.use_cases.shared.principal import Principal

#: The public document is cheap to build, but it is read on every page render of the website.
PUBLIC_TTL_SECONDS = 300


# ---- views ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RobotsRuleView:
    user_agent: str
    allow: list[str]
    disallow: list[str]

    @classmethod
    def of(cls, r: RobotsRule) -> RobotsRuleView:
        return cls(user_agent=r.user_agent, allow=list(r.allow), disallow=list(r.disallow))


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
class FaqView:
    question: str
    answer: str

    @classmethod
    def of(cls, f: FaqItem) -> FaqView:
        return cls(question=f.question, answer=f.answer)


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
    robots_rules: list[RobotsRuleView]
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
            robots_rules=[RobotsRuleView.of(r) for r in s.robots_rules],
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
    faq: list[FaqView]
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
            faq=[FaqView.of(f) for f in c.faq],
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


# ---- the public document -------------------------------------------------------------------


def _iso(at: datetime | None) -> str | None:
    return at.isoformat() if at else None


def public_document(site: SiteSettings, pages: Sequence[PageSeo]) -> dict[str, Any]:
    """Everything the website renders, with each page's fallbacks already applied.

    An empty ``canonical_url`` means "this page's own address": only the website knows its
    origin. An empty image means "use the site's generated social card".
    """
    rendered: list[dict[str, Any]] = []
    for page in sorted(pages, key=lambda p: (p.app.value != "website", p.app.value, p.path)):
        c = page.content
        description = c.description or site.default_description
        og_title = c.og_title or c.title
        og_description = c.og_description or description
        index = c.index and site.indexing_enabled
        rendered.append(
            {
                "app": page.app.value,
                "path": page.path,
                "title": c.title,
                "description": description,
                "keywords": list(c.keywords or site.default_keywords),
                "canonical_url": c.canonical_url,
                "open_graph": {
                    "title": og_title,
                    "description": og_description,
                    "image_url": c.og_image_url or site.default_og_image_url,
                    "image_alt": c.og_image_alt or site.default_og_image_alt or og_title,
                },
                "twitter": {
                    "card": c.twitter_card.value,
                    "title": c.twitter_title or og_title,
                    "description": c.twitter_description or og_description,
                },
                "robots": {"index": index, "follow": c.follow and site.indexing_enabled},
                "sitemap": {
                    "include": c.in_sitemap and index,
                    "change_frequency": c.change_frequency.value,
                    "priority": c.priority,
                },
                "faq": [{"question": f.question, "answer": f.answer} for f in c.faq],
                "updated_at": _iso(page.updated_at),
            }
        )
    stamps = [at for at in [site.updated_at, *(p.updated_at for p in pages)] if at is not None]
    org = site.organization
    return {
        "site": {
            "site_name": site.site_name,
            "short_name": site.short_name,
            "tagline": site.tagline,
            "description": site.default_description,
            "keywords": list(site.default_keywords),
            "locale": site.locale,
            "twitter_site": site.twitter_site,
            "og_image_url": site.default_og_image_url,
            "og_image_alt": site.default_og_image_alt,
            "organization": {
                "name": org.name,
                "legal_name": org.legal_name,
                "logo_url": org.logo_url,
                "email": org.email,
                "phone": org.phone,
                "same_as": list(org.same_as),
            },
            "application": {
                "category": site.application_category,
                "operating_system": site.operating_system,
            },
            "indexing_enabled": site.indexing_enabled,
            "robots_rules": [
                {"user_agent": r.user_agent, "allow": list(r.allow), "disallow": list(r.disallow)}
                for r in site.robots_rules
            ],
            "verification": {
                "google": site.google_site_verification,
                "bing": site.bing_site_verification,
            },
            "updated_at": _iso(site.updated_at),
        },
        "pages": rendered,
        "updated_at": _iso(max(stamps)) if stamps else None,
    }


def etag_for(body: dict[str, Any]) -> str:
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()[:32]


@dataclass(frozen=True, slots=True)
class PublicSeoDocument:
    body: dict[str, Any]
    etag: str


class GetPublicSeo:
    def __init__(self, *, uow_factory: UnitOfWorkFactory, cache: Cache, clock: Clock) -> None:
        self._uow_factory = uow_factory
        self._cache = cache
        self._clock = clock

    async def __call__(self) -> PublicSeoDocument:
        cached = await self._cache.get_json(cache_keys.SEO_PUBLIC)
        if (
            isinstance(cached, dict)
            and isinstance(cached.get("etag"), str)
            and isinstance(cached.get("body"), dict)
        ):
            return PublicSeoDocument(body=cached["body"], etag=cached["etag"])
        async with self._uow_factory(Scope.registry(), read_only=True) as uow:
            site = await uow.seo.get_site() or default_site()
            pages = await uow.seo.list_pages()
        if not any(p.is_home for p in pages):
            # Never publish a site without its home page, even if someone removed the row.
            now = self._clock.now()
            pages = [
                PageSeo(
                    id=new_id(),
                    path=HOME_PATH,
                    content=default_home_content(),
                    version=1,
                    created_at=now,
                    updated_at=now,
                ),
                *pages,
            ]
        body = public_document(site, pages)
        document = PublicSeoDocument(body=body, etag=etag_for(body))
        await self._cache.set_json(
            cache_keys.SEO_PUBLIC,
            {"etag": document.etag, "body": document.body},
            PUBLIC_TTL_SECONDS,
        )
        return document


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
class RobotsRuleInput:
    user_agent: str
    allow: Sequence[str]
    disallow: Sequence[str]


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
    robots_rules: Sequence[RobotsRuleInput]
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
            robots_rules=[
                RobotsRule.of(r.user_agent, r.allow, r.disallow) for r in cmd.robots_rules
            ],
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
class FaqInput:
    question: str
    answer: str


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
    faq: Sequence[FaqInput]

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
            faq_items=[(f.question, f.answer) for f in self.faq],
        )


@dataclass(frozen=True, slots=True)
class CreateSeoPageCommand:
    path: str
    content: PageContentInput
    app: str = "website"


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
            app=seo_app(cmd.app),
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
            if await uow.seo.count_pages() >= PAGES_MAX:
                raise ValidationFailed(
                    f"The site can have at most {PAGES_MAX} pages here.",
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
