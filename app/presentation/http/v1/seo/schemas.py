"""Search and social metadata: the public document and the owner console's editor."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field

from app.presentation.http.v1.schemas import ApiModel

ChangeFrequency = Literal["always", "hourly", "daily", "weekly", "monthly", "yearly", "never"]
TwitterCard = Literal["summary", "summary_large_image"]
SeoApp = Literal["website", "school_app"]

_URL = Field(default="", max_length=500, description="https address or a path on the site.")


# ---- shared pieces -------------------------------------------------------------------------


class RobotsRuleBody(ApiModel):
    user_agent: str = Field(min_length=1, max_length=64, examples=["*"])
    allow: list[str] = Field(default_factory=list, max_length=50)
    disallow: list[str] = Field(default_factory=list, max_length=50)


class OrganizationBody(ApiModel):
    name: str = Field(min_length=1, max_length=120)
    legal_name: str = Field(default="", max_length=120)
    logo_url: str = _URL
    email: str = Field(default="", max_length=254)
    phone: str = Field(default="", max_length=32)
    same_as: list[str] = Field(
        default_factory=list, max_length=10, description="Profile links (LinkedIn, X, ...)."
    )


class FaqBody(ApiModel):
    question: str = Field(min_length=1, max_length=300)
    answer: str = Field(min_length=1, max_length=2000)


# ---- public document -----------------------------------------------------------------------


class PublicApplication(ApiModel):
    category: str
    operating_system: str


class PublicVerification(ApiModel):
    google: str
    bing: str


class PublicSite(ApiModel):
    site_name: str
    short_name: str
    tagline: str
    description: str
    keywords: list[str]
    locale: str
    twitter_site: str
    og_image_url: str = Field(description="Empty: use the site's generated social card.")
    og_image_alt: str
    organization: OrganizationBody
    application: PublicApplication
    indexing_enabled: bool
    robots_rules: list[RobotsRuleBody]
    verification: PublicVerification
    updated_at: datetime | None


class PublicOpenGraph(ApiModel):
    title: str
    description: str
    image_url: str = Field(description="Empty: use the site's generated social card.")
    image_alt: str


class PublicTwitter(ApiModel):
    card: TwitterCard
    title: str
    description: str


class PublicRobots(ApiModel):
    index: bool
    follow: bool


class PublicSitemap(ApiModel):
    include: bool
    change_frequency: ChangeFrequency
    priority: float


class PublicPage(ApiModel):
    app: SeoApp = Field(
        description="website (the marketing site) or school_app (its sign-in and register pages)."
    )
    path: str
    title: str = Field(description="The full title, used as is.")
    description: str
    keywords: list[str]
    canonical_url: str = Field(description="Empty: the page's own address.")
    open_graph: PublicOpenGraph
    twitter: PublicTwitter
    robots: PublicRobots
    sitemap: PublicSitemap
    faq: list[FaqBody]
    updated_at: datetime | None


class PublicSeoResponse(ApiModel):
    """Everything the website needs, with each page's fallbacks already applied."""

    site: PublicSite
    pages: list[PublicPage]
    updated_at: datetime | None


# ---- owner console -------------------------------------------------------------------------


class SiteSeoResponse(ApiModel):
    site_name: str
    short_name: str
    tagline: str
    default_description: str
    default_keywords: list[str]
    locale: str
    twitter_site: str
    default_og_image_url: str
    default_og_image_alt: str
    organization: OrganizationBody
    application_category: str
    operating_system: str
    indexing_enabled: bool
    robots_rules: list[RobotsRuleBody]
    google_site_verification: str
    bing_site_verification: str
    version: int
    updated_at: datetime | None
    updated_by: UUID | None


class SeoPageResponse(ApiModel):
    id: UUID
    app: SeoApp
    path: str
    title: str
    description: str
    keywords: list[str]
    canonical_url: str
    og_title: str
    og_description: str
    og_image_url: str
    og_image_alt: str
    twitter_card: TwitterCard
    twitter_title: str
    twitter_description: str
    index: bool
    follow: bool
    in_sitemap: bool
    change_frequency: ChangeFrequency
    priority: float
    faq: list[FaqBody]
    version: int
    created_at: datetime
    updated_at: datetime
    updated_by: UUID | None


class SeoSettingsResponse(ApiModel):
    site: SiteSeoResponse
    pages: list[SeoPageResponse]


class UpdateSiteSeoRequest(ApiModel):
    version: int = Field(ge=1, description="The version you loaded; a newer one is refused.")
    site_name: str = Field(min_length=1, max_length=120)
    short_name: str = Field(min_length=1, max_length=40)
    tagline: str = Field(default="", max_length=160)
    default_description: str = Field(min_length=1, max_length=320)
    default_keywords: list[str] = Field(default_factory=list, max_length=30)
    locale: str = Field(default="en_NG", max_length=5)
    twitter_site: str = Field(default="", max_length=16, examples=["@masms"])
    default_og_image_url: str = _URL
    default_og_image_alt: str = Field(default="", max_length=200)
    organization: OrganizationBody
    application_category: str = Field(default="EducationalApplication", max_length=64)
    operating_system: str = Field(default="Web", max_length=60)
    indexing_enabled: bool = True
    robots_rules: list[RobotsRuleBody] = Field(default_factory=list, max_length=20)
    google_site_verification: str = Field(default="", max_length=100)
    bing_site_verification: str = Field(default="", max_length=100)


class SeoPageContentBody(ApiModel):
    title: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=320)
    keywords: list[str] = Field(default_factory=list, max_length=30)
    canonical_url: str = _URL
    og_title: str = Field(default="", max_length=120)
    og_description: str = Field(default="", max_length=320)
    og_image_url: str = _URL
    og_image_alt: str = Field(default="", max_length=200)
    twitter_card: TwitterCard = "summary_large_image"
    twitter_title: str = Field(default="", max_length=120)
    twitter_description: str = Field(default="", max_length=320)
    index: bool = True
    follow: bool = True
    in_sitemap: bool = True
    change_frequency: ChangeFrequency = "monthly"
    priority: float = Field(default=0.5, ge=0, le=1)
    faq: list[FaqBody] = Field(default_factory=list, max_length=20)


class CreateSeoPageRequest(SeoPageContentBody):
    app: SeoApp = Field(
        default="website",
        description="school_app accepts only its public pages: /register and /sign-in.",
    )
    path: str = Field(min_length=1, max_length=200, examples=["/pricing"])


class UpdateSeoPageRequest(SeoPageContentBody):
    version: int = Field(ge=1, description="The version you loaded; a newer one is refused.")
