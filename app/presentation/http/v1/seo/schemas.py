"""Search and social metadata for the school app's public pages, and the console's editor."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.presentation.http.v1.schemas import ApiModel

ChangeFrequency = Literal["always", "hourly", "daily", "weekly", "monthly", "yearly", "never"]
TwitterCard = Literal["summary", "summary_large_image"]
SeoApp = Literal["school_app"]
SchoolAppSlug = Literal["register", "sign-in"]

_URL = Field(default="", max_length=500, description="https address or a path on the site.")


# ---- shared pieces -------------------------------------------------------------------------


class OrganizationBody(ApiModel):
    name: str = Field(min_length=1, max_length=120)
    legal_name: str = Field(default="", max_length=120)
    logo_url: str = _URL
    email: str = Field(default="", max_length=254)
    phone: str = Field(default="", max_length=32)
    same_as: list[str] = Field(
        default_factory=list, max_length=10, description="Profile links (LinkedIn, X, ...)."
    )


# ---- public answers (camelCase, as the school app's pages read them) ------------------------


class _Public(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class Verification(_Public):
    google: str | None
    bing: str | None


class SeoBlock(_Public):
    """A page's search and social metadata, with every fallback already applied."""

    metaTitle: str = Field(description="The full <title>, used as is.")  # noqa: N815
    metaDescription: str  # noqa: N815
    keywords: list[str]
    canonicalUrl: str = Field(description="Absolute address search engines should index.")  # noqa: N815
    ogTitle: str  # noqa: N815
    ogDescription: str  # noqa: N815
    ogImage: str | None = Field(  # noqa: N815
        description="Absolute address of the social image; null: use the generated card."
    )
    ogImageAlt: str  # noqa: N815
    ogSiteName: str  # noqa: N815
    ogLocale: str  # noqa: N815
    twitterCard: TwitterCard  # noqa: N815
    twitterTitle: str  # noqa: N815
    twitterDescription: str  # noqa: N815
    twitterSite: str | None  # noqa: N815
    noIndex: bool = Field(description="Keep this page out of search results.")  # noqa: N815
    noFollow: bool  # noqa: N815
    verification: Verification
    schema_: dict[str, Any] = Field(
        alias="schema",
        description="schema.org JSON-LD (@graph of Organization, SoftwareApplication, WebPage).",
    )
    updatedAt: datetime | None  # noqa: N815


class SchoolAppPageData(_Public):
    slug: SchoolAppSlug
    path: str
    url: str
    trialDays: int | None = Field(  # noqa: N815
        default=None, description="Length of the free trial (register page only)."
    )


class SchoolAppPageResponse(_Public):
    """One public page of the school app: its data and its search and social metadata."""

    data: SchoolAppPageData
    seo: SeoBlock


class SchoolAppIndexPage(_Public):
    slug: SchoolAppSlug
    path: str
    url: str
    noIndex: bool  # noqa: N815
    inSitemap: bool  # noqa: N815
    changeFrequency: ChangeFrequency  # noqa: N815
    priority: float
    updatedAt: datetime | None  # noqa: N815


class SchoolAppIndexData(_Public):
    baseUrl: str  # noqa: N815
    indexingEnabled: bool  # noqa: N815
    pages: list[SchoolAppIndexPage]


class SchoolAppIndexResponse(_Public):
    """What the school app's robots.txt and sitemap.xml are built from."""

    data: SchoolAppIndexData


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


class CreateSeoPageRequest(SeoPageContentBody):
    path: Literal["/register", "/sign-in"] = Field(
        description="One of the school app's public pages."
    )


class UpdateSeoPageRequest(SeoPageContentBody):
    version: int = Field(ge=1, description="The version you loaded; a newer one is refused.")
