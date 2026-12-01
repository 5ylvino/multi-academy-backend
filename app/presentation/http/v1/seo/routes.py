"""Search and social metadata: the school app's public pages, and the owner console's editor."""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response, status
from fastapi.responses import JSONResponse

from app.presentation.http.dependencies.auth import PlatformPrincipal
from app.presentation.http.dependencies.context import UseCasesDep
from app.presentation.http.v1.seo.schemas import (
    CreateSeoPageRequest,
    SchoolAppIndexResponse,
    SchoolAppPageResponse,
    SchoolAppSlug,
    SeoPageContentBody,
    SeoPageResponse,
    SeoSettingsResponse,
    SiteSeoResponse,
    UpdateSeoPageRequest,
    UpdateSiteSeoRequest,
)
from app.use_cases.seo.seo import (
    CreateSeoPageCommand,
    OrganizationInput,
    PageContentInput,
    PublicAnswer,
    UpdateSeoPageCommand,
    UpdateSiteSeoCommand,
)

public_router = APIRouter(prefix="/school-app/pages", tags=["school app pages"])
platform_router = APIRouter(prefix="/platform/seo", tags=["platform seo"])

#: Browsers keep it a minute; shared caches (the school app's data cache, a CDN) five minutes, and
#: may serve a stale copy while refetching, or for a day if the API is failing.
PUBLIC_CACHE_CONTROL = (
    "public, max-age=60, s-maxage=300, stale-while-revalidate=600, stale-if-error=86400"
)


def _matches(if_none_match: str | None, etag: str) -> bool:
    if not if_none_match:
        return False
    tags = {t.strip().removeprefix("W/") for t in if_none_match.split(",")}
    return "*" in tags or etag in tags


def _public(request: Request, answer: PublicAnswer) -> Response:
    etag = f'"{answer.etag}"'
    headers = {"ETag": etag, "Cache-Control": PUBLIC_CACHE_CONTROL}
    if _matches(request.headers.get("if-none-match"), etag):
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    return JSONResponse(answer.body, headers=headers)


_NOT_MODIFIED: dict[int | str, dict[str, Any]] = {
    304: {"description": "Not modified since the ETag you sent."}
}


@public_router.get(
    "",
    response_model=SchoolAppIndexResponse,
    responses=_NOT_MODIFIED,
    summary="The school app's public pages, for its robots.txt and sitemap",
)
async def school_app_pages(request: Request, uc: UseCasesDep) -> Response:
    """Which public pages search engines may crawl and list, and how often they change. No
    account needed. Send `If-None-Match` with the last `ETag` to get a `304`."""
    return _public(request, await uc.school_app_pages())


@public_router.get(
    "/{slug}",
    response_model=SchoolAppPageResponse,
    responses={**_NOT_MODIFIED, 404: {"description": "No search settings for that page."}},
    summary="One public page of the school app, with its SEO",
)
async def school_app_page(slug: SchoolAppSlug, request: Request, uc: UseCasesDep) -> Response:
    """The page's data plus its `seo` block: meta title and description, canonical address,
    social image and cards, whether to keep it out of search engines, and its schema.org
    structured data, with every fallback applied. No account needed. A `404` means the page has
    no search settings, so it should stay out of search. Send `If-None-Match` with the last
    `ETag` to get a `304`."""
    return _public(request, await uc.school_app_page(slug))


@platform_router.get("", response_model=SeoSettingsResponse)
async def seo_settings(principal: PlatformPrincipal, uc: UseCasesDep) -> SeoSettingsResponse:
    """The settings and every school app page, as editors set them (no fallbacks applied)."""
    return SeoSettingsResponse.model_validate(await uc.seo_settings(principal))


@platform_router.put("/site", response_model=SiteSeoResponse)
async def update_site_seo(
    body: UpdateSiteSeoRequest, principal: PlatformPrincipal, uc: UseCasesDep
) -> SiteSeoResponse:
    o = body.organization
    view = await uc.update_site_seo(
        principal,
        UpdateSiteSeoCommand(
            version=body.version,
            site_name=body.site_name,
            short_name=body.short_name,
            tagline=body.tagline,
            default_description=body.default_description,
            default_keywords=body.default_keywords,
            locale=body.locale,
            twitter_site=body.twitter_site,
            default_og_image_url=body.default_og_image_url,
            default_og_image_alt=body.default_og_image_alt,
            organization=OrganizationInput(
                name=o.name,
                legal_name=o.legal_name,
                logo_url=o.logo_url,
                email=o.email,
                phone=o.phone,
                same_as=o.same_as,
            ),
            application_category=body.application_category,
            operating_system=body.operating_system,
            indexing_enabled=body.indexing_enabled,
            google_site_verification=body.google_site_verification,
            bing_site_verification=body.bing_site_verification,
        ),
    )
    return SiteSeoResponse.model_validate(view)


def _content(body: SeoPageContentBody) -> PageContentInput:
    return PageContentInput(
        title=body.title,
        description=body.description,
        keywords=body.keywords,
        canonical_url=body.canonical_url,
        og_title=body.og_title,
        og_description=body.og_description,
        og_image_url=body.og_image_url,
        og_image_alt=body.og_image_alt,
        twitter_card=body.twitter_card,
        twitter_title=body.twitter_title,
        twitter_description=body.twitter_description,
        index=body.index,
        follow=body.follow,
        in_sitemap=body.in_sitemap,
        change_frequency=body.change_frequency,
        priority=body.priority,
    )


@platform_router.post("/pages", response_model=SeoPageResponse, status_code=status.HTTP_201_CREATED)
async def create_seo_page(
    body: CreateSeoPageRequest, principal: PlatformPrincipal, uc: UseCasesDep
) -> SeoPageResponse:
    view = await uc.create_seo_page(
        principal, CreateSeoPageCommand(path=body.path, content=_content(body))
    )
    return SeoPageResponse.model_validate(view)


@platform_router.put("/pages/{page_id}", response_model=SeoPageResponse)
async def update_seo_page(
    page_id: UUID, body: UpdateSeoPageRequest, principal: PlatformPrincipal, uc: UseCasesDep
) -> SeoPageResponse:
    view = await uc.update_seo_page(
        principal,
        UpdateSeoPageCommand(page_id=page_id, version=body.version, content=_content(body)),
    )
    return SeoPageResponse.model_validate(view)


@platform_router.delete("/pages/{page_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_seo_page(
    page_id: UUID,
    principal: PlatformPrincipal,
    uc: UseCasesDep,
    version: Annotated[int, Query(ge=1, description="The version you loaded.")],
) -> Response:
    await uc.delete_seo_page(principal, page_id, version=version)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
