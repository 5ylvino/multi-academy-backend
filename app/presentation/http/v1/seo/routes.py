"""Search and social metadata: the public website's document, and the owner console's editor."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response, status
from fastapi.responses import JSONResponse

from app.presentation.http.dependencies.auth import PlatformPrincipal
from app.presentation.http.dependencies.context import UseCasesDep
from app.presentation.http.v1.seo.schemas import (
    CreateSeoPageRequest,
    PublicSeoResponse,
    SeoPageContentBody,
    SeoPageResponse,
    SeoSettingsResponse,
    SiteSeoResponse,
    UpdateSeoPageRequest,
    UpdateSiteSeoRequest,
)
from app.use_cases.seo.seo import (
    CreateSeoPageCommand,
    FaqInput,
    OrganizationInput,
    PageContentInput,
    RobotsRuleInput,
    UpdateSeoPageCommand,
    UpdateSiteSeoCommand,
)

public_router = APIRouter(tags=["seo"])
platform_router = APIRouter(prefix="/platform/seo", tags=["platform seo"])

#: Browsers keep it a minute; shared caches (the website's data cache, a CDN) five minutes, and
#: may serve a stale copy while refetching, or for a day if the API is failing.
PUBLIC_CACHE_CONTROL = (
    "public, max-age=60, s-maxage=300, stale-while-revalidate=600, stale-if-error=86400"
)


def _matches(if_none_match: str | None, etag: str) -> bool:
    if not if_none_match:
        return False
    tags = {t.strip().removeprefix("W/") for t in if_none_match.split(",")}
    return "*" in tags or etag in tags


@public_router.get(
    "/seo",
    response_model=PublicSeoResponse,
    responses={304: {"description": "Not modified since the ETag you sent."}},
    summary="The public website's search and social metadata",
)
async def public_seo(request: Request, uc: UseCasesDep) -> Response:
    """Every public page's title, description, social cards, robots and sitemap hints, plus the
    site's structured data and robots rules. No account needed. Send `If-None-Match` with the
    last `ETag` to get a `304` when nothing changed."""
    document = await uc.public_seo()
    etag = f'"{document.etag}"'
    headers = {"ETag": etag, "Cache-Control": PUBLIC_CACHE_CONTROL, "Vary": "Accept-Encoding"}
    if _matches(request.headers.get("if-none-match"), etag):
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    return JSONResponse(document.body, headers=headers)


@platform_router.get("", response_model=SeoSettingsResponse)
async def seo_settings(principal: PlatformPrincipal, uc: UseCasesDep) -> SeoSettingsResponse:
    """The site settings and every page, as editors set them (no fallbacks applied)."""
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
            robots_rules=[
                RobotsRuleInput(user_agent=r.user_agent, allow=r.allow, disallow=r.disallow)
                for r in body.robots_rules
            ],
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
        faq=[FaqInput(question=f.question, answer=f.answer) for f in body.faq],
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
