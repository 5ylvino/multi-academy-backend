"""Search and social metadata for the school app's public pages.

Only the school app's signed-out pages, ``/register`` and ``/sign-in`` on ``app.mas.ng``, can be
found by search engines; everything else in the school app needs an account and is never indexed.
Two things are managed here:

- **Settings** (one record): the names the product goes by, default description, keywords and
  social image, the organisation behind it (for structured data), search console verification
  tokens and a switch that hides the school app's pages from search engines.
- **Pages** (one per public path): the title and description search engines show, keywords,
  canonical address, Open Graph and X (Twitter) cards, and whether the page is indexed and listed
  in the sitemap.

Everything here is public by nature (it ends up in the page's HTML), but only owner-console staff
may change it. Every change bumps a version number so two people editing at once can't silently
overwrite each other.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from urllib.parse import urlsplit
from uuid import UUID

from app.domain.shared.errors import Conflict, ValidationFailed
from app.domain.shared.value_objects import EmailAddress

SITE_NAME_MAX = 120
SHORT_NAME_MAX = 40
TAGLINE_MAX = 160
TITLE_MAX = 120
DESCRIPTION_MAX = 320
KEYWORD_MAX = 60
KEYWORDS_MAX = 30
ALT_MAX = 200
URL_MAX = 500
PATH_MAX = 200
SAME_AS_MAX = 10

_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_PAGE_PATH = re.compile(r"^/(?:[a-z0-9]+(?:-[a-z0-9]+)*(?:/[a-z0-9]+(?:-[a-z0-9]+)*)*)?$")
_TWITTER = re.compile(r"^@[A-Za-z0-9_]{1,15}$")
_LOCALE = re.compile(r"^[a-z]{2}_[A-Z]{2}$")
_TOKEN = re.compile(r"^[A-Za-z0-9_-]{1,100}$")
_PHONE = re.compile(r"^\+?[0-9 ()-]{7,32}$")
_SCHEMA_TYPE = re.compile(r"^[A-Z][A-Za-z]{1,60}$")


class ChangeFrequency(StrEnum):
    """The sitemap's hint for how often a page changes."""

    ALWAYS = "always"
    HOURLY = "hourly"
    DAILY = "daily"
    WEEKLY = "weekly"
    MONTHLY = "monthly"
    YEARLY = "yearly"
    NEVER = "never"


class SeoApp(StrEnum):
    """Which public front door a page belongs to.

    Only ``school_app`` (``app.mas.ng``) is managed here: its signed-out pages are the only ones
    search engines can reach. The marketing site keeps the metadata it ships with.
    """

    SCHOOL_APP = "school_app"


#: The school app's pages that anyone can open without an account, and so may be indexed,
#: by the slug the public API names them with.
SCHOOL_APP_PAGES: dict[str, str] = {"register": "/register", "sign-in": "/sign-in"}
SCHOOL_APP_PUBLIC_PATHS: tuple[str, ...] = tuple(SCHOOL_APP_PAGES.values())


def slug_for(path: str) -> str:
    return next(slug for slug, p in SCHOOL_APP_PAGES.items() if p == path)


def seo_app(value: str) -> SeoApp:
    try:
        return SeoApp(value)
    except ValueError as exc:
        raise ValidationFailed("Unknown app.", details={"field": "app"}) from exc


class TwitterCard(StrEnum):
    SUMMARY = "summary"
    SUMMARY_LARGE_IMAGE = "summary_large_image"


# ---- field rules ---------------------------------------------------------------------------


def _text(
    value: str, *, field: str, max_len: int, required: bool = False, multiline: bool = False
) -> str:
    cleaned = _CONTROL.sub("", value).strip()
    if not multiline:
        cleaned = " ".join(cleaned.split())
    if required and not cleaned:
        raise ValidationFailed("This field is required.", details={"field": field})
    if len(cleaned) > max_len:
        raise ValidationFailed(f"Keep this under {max_len} characters.", details={"field": field})
    return cleaned


def _pattern(value: str, *, field: str, rule: re.Pattern[str], message: str) -> str:
    cleaned = value.strip()
    if cleaned and not rule.match(cleaned):
        raise ValidationFailed(message, details={"field": field})
    return cleaned


def url(value: str, *, field: str, allow_relative: bool = True) -> str:
    """An https address, or (where allowed) a path on this site such as ``/og/home.png``.

    Empty means "not set". Credentials, odd ports and other schemes are refused: these values are
    printed into every page's HTML, so they must never become a way to point at something unsafe.
    """
    cleaned = value.strip()
    if not cleaned:
        return ""
    if len(cleaned) > URL_MAX or any(c.isspace() for c in cleaned) or _CONTROL.search(cleaned):
        raise ValidationFailed("Enter a valid web address.", details={"field": field})
    if cleaned.startswith("/"):
        if not allow_relative or cleaned.startswith("//") or "\\" in cleaned:
            raise ValidationFailed(
                "Enter a full address starting with https://.", details={"field": field}
            )
        return cleaned
    try:
        parts = urlsplit(cleaned)
        port = parts.port
    except ValueError as exc:
        raise ValidationFailed("Enter a valid web address.", details={"field": field}) from exc
    if (
        parts.scheme != "https"
        or not parts.hostname
        or "." not in parts.hostname
        or parts.username is not None
        or parts.password is not None
        or port not in (None, 443)
    ):
        raise ValidationFailed(
            "Enter a full address starting with https://.", details={"field": field}
        )
    return cleaned


def page_path(value: str) -> str:
    """A public page's path: ``/`` or lowercase words joined by hyphens, e.g. ``/pricing``."""
    cleaned = value.strip()
    if len(cleaned) > 1:
        cleaned = cleaned.rstrip("/")
    if len(cleaned) > PATH_MAX or not _PAGE_PATH.match(cleaned):
        raise ValidationFailed(
            "Use a path like /pricing: lowercase letters, digits and hyphens.",
            details={"field": "path"},
        )
    return cleaned


def keywords(values: Iterable[str], *, field: str = "keywords") -> tuple[str, ...]:
    """Trimmed, de-duplicated (ignoring case) and in the order given."""
    seen: set[str] = set()
    out: list[str] = []
    for raw in values:
        word = _text(raw, field=field, max_len=KEYWORD_MAX)
        if word and word.lower() not in seen:
            seen.add(word.lower())
            out.append(word)
    if len(out) > KEYWORDS_MAX:
        raise ValidationFailed(f"Use at most {KEYWORDS_MAX} keywords.", details={"field": field})
    return tuple(out)


# ---- values --------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Organization:
    """The company behind the site, published as schema.org ``Organization``."""

    name: str
    legal_name: str = ""
    logo_url: str = ""
    email: str = ""
    phone: str = ""
    same_as: tuple[str, ...] = ()

    @classmethod
    def of(
        cls,
        *,
        name: str,
        legal_name: str = "",
        logo_url: str = "",
        email: str = "",
        phone: str = "",
        same_as: Iterable[str] = (),
    ) -> Organization:
        profiles: list[str] = []
        for raw in same_as:
            link = url(raw, field="organization.same_as", allow_relative=False)
            if link and link not in profiles:
                profiles.append(link)
        if len(profiles) > SAME_AS_MAX:
            raise ValidationFailed(
                f"Use at most {SAME_AS_MAX} profile links.",
                details={"field": "organization.same_as"},
            )
        return cls(
            name=_text(name, field="organization.name", max_len=SITE_NAME_MAX, required=True),
            legal_name=_text(legal_name, field="organization.legal_name", max_len=SITE_NAME_MAX),
            logo_url=url(logo_url, field="organization.logo_url"),
            email=EmailAddress(email).value if email.strip() else "",
            phone=_pattern(
                " ".join(phone.split()),
                field="organization.phone",
                rule=_PHONE,
                message="Enter a valid phone number.",
            ),
            same_as=tuple(profiles),
        )


# ---- site settings -------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SiteSettings:
    site_name: str
    short_name: str
    tagline: str
    default_description: str
    default_keywords: tuple[str, ...]
    locale: str
    twitter_site: str
    default_og_image_url: str
    default_og_image_alt: str
    organization: Organization
    application_category: str
    operating_system: str
    indexing_enabled: bool
    google_site_verification: str
    bing_site_verification: str
    version: int = 1
    updated_at: datetime | None = None
    updated_by: UUID | None = None

    @classmethod
    def build(
        cls,
        *,
        site_name: str,
        short_name: str,
        tagline: str,
        default_description: str,
        default_keywords: Iterable[str],
        locale: str,
        twitter_site: str,
        default_og_image_url: str,
        default_og_image_alt: str,
        organization: Organization,
        application_category: str,
        operating_system: str,
        indexing_enabled: bool,
        google_site_verification: str,
        bing_site_verification: str,
        version: int = 1,
        updated_at: datetime | None = None,
        updated_by: UUID | None = None,
    ) -> SiteSettings:
        return cls(
            site_name=_text(site_name, field="site_name", max_len=SITE_NAME_MAX, required=True),
            short_name=_text(short_name, field="short_name", max_len=SHORT_NAME_MAX, required=True),
            tagline=_text(tagline, field="tagline", max_len=TAGLINE_MAX),
            default_description=_text(
                default_description,
                field="default_description",
                max_len=DESCRIPTION_MAX,
                required=True,
            ),
            default_keywords=keywords(default_keywords, field="default_keywords"),
            locale=_pattern(
                locale or "en_NG",
                field="locale",
                rule=_LOCALE,
                message="Use a locale like en_NG.",
            ),
            twitter_site=_pattern(
                twitter_site,
                field="twitter_site",
                rule=_TWITTER,
                message="Use an X handle like @masms.",
            ),
            default_og_image_url=url(default_og_image_url, field="default_og_image_url"),
            default_og_image_alt=_text(
                default_og_image_alt, field="default_og_image_alt", max_len=ALT_MAX
            ),
            organization=organization,
            application_category=_pattern(
                application_category or "EducationalApplication",
                field="application_category",
                rule=_SCHEMA_TYPE,
                message="Use a schema.org category like EducationalApplication.",
            ),
            operating_system=_text(
                operating_system or "Web", field="operating_system", max_len=60, required=True
            ),
            indexing_enabled=indexing_enabled,
            google_site_verification=_pattern(
                google_site_verification,
                field="google_site_verification",
                rule=_TOKEN,
                message="Paste only the token from the verification tag.",
            ),
            bing_site_verification=_pattern(
                bing_site_verification,
                field="bing_site_verification",
                rule=_TOKEN,
                message="Paste only the token from the verification tag.",
            ),
            version=version,
            updated_at=updated_at,
            updated_by=updated_by,
        )

    def revise(
        self, changed: SiteSettings, *, expected_version: int, actor_id: UUID, now: datetime
    ) -> SiteSettings:
        """Take ``changed``'s values if nobody else saved since ``expected_version``."""
        check_version(self.version, expected_version)
        return replace(changed, version=self.version + 1, updated_at=now, updated_by=actor_id)


def check_version(current: int, expected: int) -> None:
    if current != expected:
        raise Conflict(
            "Someone else saved a change while you were editing. Reload to see it, then try again.",
            code="stale_version",
            details={"field": "version", "current_version": current},
        )


# ---- pages ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PageContent:
    """What an editor sets for one page. Empty strings mean "use the site's default"."""

    title: str
    description: str = ""
    keywords: tuple[str, ...] = ()
    canonical_url: str = ""
    og_title: str = ""
    og_description: str = ""
    og_image_url: str = ""
    og_image_alt: str = ""
    twitter_card: TwitterCard = TwitterCard.SUMMARY_LARGE_IMAGE
    twitter_title: str = ""
    twitter_description: str = ""
    index: bool = True
    follow: bool = True
    in_sitemap: bool = True
    change_frequency: ChangeFrequency = ChangeFrequency.MONTHLY
    #: 0.0 to 1.0 in steps of 0.1, kept as tenths so it never drifts.
    priority_tenths: int = 5

    @classmethod
    def build(
        cls,
        *,
        title: str,
        description: str = "",
        keywords_: Iterable[str] = (),
        canonical_url: str = "",
        og_title: str = "",
        og_description: str = "",
        og_image_url: str = "",
        og_image_alt: str = "",
        twitter_card: str = TwitterCard.SUMMARY_LARGE_IMAGE.value,
        twitter_title: str = "",
        twitter_description: str = "",
        index: bool = True,
        follow: bool = True,
        in_sitemap: bool = True,
        change_frequency: str = ChangeFrequency.MONTHLY.value,
        priority: float = 0.5,
    ) -> PageContent:
        tenths = round(priority * 10)
        if not 0 <= tenths <= 10 or abs(priority * 10 - tenths) > 1e-6:
            raise ValidationFailed(
                "Priority is a number from 0.0 to 1.0 in steps of 0.1.",
                details={"field": "priority"},
            )
        try:
            card = TwitterCard(twitter_card)
        except ValueError as exc:
            raise ValidationFailed("Unknown card type.", details={"field": "twitter_card"}) from exc
        try:
            frequency = ChangeFrequency(change_frequency)
        except ValueError as exc:
            raise ValidationFailed(
                "Unknown change frequency.", details={"field": "change_frequency"}
            ) from exc
        if in_sitemap and not index:
            raise ValidationFailed(
                "A page hidden from search engines can't be listed in the sitemap.",
                details={"field": "in_sitemap"},
            )
        return cls(
            title=_text(title, field="title", max_len=TITLE_MAX, required=True),
            description=_text(description, field="description", max_len=DESCRIPTION_MAX),
            keywords=keywords(keywords_),
            canonical_url=url(canonical_url, field="canonical_url"),
            og_title=_text(og_title, field="og_title", max_len=TITLE_MAX),
            og_description=_text(og_description, field="og_description", max_len=DESCRIPTION_MAX),
            og_image_url=url(og_image_url, field="og_image_url"),
            og_image_alt=_text(og_image_alt, field="og_image_alt", max_len=ALT_MAX),
            twitter_card=card,
            twitter_title=_text(twitter_title, field="twitter_title", max_len=TITLE_MAX),
            twitter_description=_text(
                twitter_description, field="twitter_description", max_len=DESCRIPTION_MAX
            ),
            index=index,
            follow=follow,
            in_sitemap=in_sitemap,
            change_frequency=frequency,
            priority_tenths=tenths,
        )

    @property
    def priority(self) -> float:
        return self.priority_tenths / 10


@dataclass(frozen=True, slots=True)
class PageSeo:
    id: UUID
    path: str
    content: PageContent
    version: int
    created_at: datetime
    updated_at: datetime
    updated_by: UUID | None = None
    app: SeoApp = SeoApp.SCHOOL_APP

    @classmethod
    def create(
        cls,
        *,
        id: UUID,
        path: str,
        content: PageContent,
        actor_id: UUID,
        now: datetime,
        app: SeoApp = SeoApp.SCHOOL_APP,
    ) -> PageSeo:
        cleaned = page_path(path)
        if cleaned not in SCHOOL_APP_PUBLIC_PATHS:
            raise ValidationFailed(
                "In the school app only the sign-in and register pages are public: "
                + ", ".join(SCHOOL_APP_PUBLIC_PATHS)
                + ".",
                details={"field": "path"},
            )
        return cls(
            id=id,
            path=cleaned,
            content=content,
            version=1,
            created_at=now,
            updated_at=now,
            updated_by=actor_id,
            app=app,
        )

    def revise(
        self, content: PageContent, *, expected_version: int, actor_id: UUID, now: datetime
    ) -> PageSeo:
        check_version(self.version, expected_version)
        return replace(
            self, content=content, version=self.version + 1, updated_at=now, updated_by=actor_id
        )

    @property
    def slug(self) -> str:
        return slug_for(self.path)

    def ensure_deletable(self, *, expected_version: int) -> None:
        check_version(self.version, expected_version)


# ---- defaults ------------------------------------------------------------------------------

#: The product's search text (landing page refresh, Dec 2026). Migration 0043 seeds the same
#: values; the public API falls back to these if the settings row is gone.
DEFAULT_DESCRIPTION = (
    "School management software built for Nigerian schools. Report cards, CBT, attendance "
    "alerts to parents, fees with online payment, WAEC and NECO entries, timetables and "
    "payroll, from Creche to SS3."
)
SCHOOL_REGISTER_DESCRIPTION = (
    "Register your school on MA-SMS and start a free trial. Set up Creche to SS3, report cards, "
    "CBT, attendance alerts to parents and fees in naira in minutes."
)
SCHOOL_SIGN_IN_DESCRIPTION = (
    "Sign in to your school's MA-SMS portal: staff, parents and students in one place for "
    "results, attendance, fees, CBT and messages."
)
DEFAULT_KEYWORDS: tuple[str, ...] = (
    "school management system",
    "school app",
    "school management app",
    "school app Nigeria",
    "school management software Nigeria",
    "school portal Nigeria",
    "report card software",
    "CBT software for schools",
    "school fees payment",
    "WAEC NECO registration",
    "MA-SMS",
    "student information system",
    "school attendance",
    "fee management",
    "academic results",
    "school admin software",
    "Nigeria school management",
)


def default_site() -> SiteSettings:
    return SiteSettings.build(
        site_name="MA-SMS — Multi-Academy School Management System",
        short_name="MA-SMS",
        tagline="The school management system built for Nigerian schools.",
        default_description=DEFAULT_DESCRIPTION,
        default_keywords=DEFAULT_KEYWORDS,
        locale="en_NG",
        twitter_site="",
        default_og_image_url="",
        default_og_image_alt="MA-SMS — Multi-Academy School Management System",
        organization=Organization.of(name="MA-SMS", logo_url="/ma-sms-logo.png"),
        application_category="EducationalApplication",
        operating_system="Web",
        indexing_enabled=True,
        google_site_verification="",
        bing_site_verification="",
    )


def default_school_pages() -> dict[str, PageContent]:
    """The school app's sign-in and register pages, as seeded by migration 0043."""
    return {
        "/register": PageContent.build(
            title="Register your school — free trial | MA-SMS",
            description=SCHOOL_REGISTER_DESCRIPTION,
            change_frequency=ChangeFrequency.MONTHLY.value,
            priority=0.9,
        ),
        "/sign-in": PageContent.build(
            title="Sign in to your school | MA-SMS",
            description=SCHOOL_SIGN_IN_DESCRIPTION,
            change_frequency=ChangeFrequency.YEARLY.value,
            priority=0.6,
        ),
    }
