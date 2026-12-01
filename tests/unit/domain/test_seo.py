"""Rules for the school app's search and social metadata, and the public SEO block."""

from __future__ import annotations

import importlib.util
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from uuid import uuid4

import pytest

from app.domain.seo.seo import (
    SCHOOL_APP_PUBLIC_PATHS,
    Organization,
    PageContent,
    PageSeo,
    SeoApp,
    SiteSettings,
    default_school_pages,
    default_site,
    keywords,
    page_path,
    url,
)
from app.domain.shared.errors import Conflict, ValidationFailed
from app.use_cases.seo.seo import etag_for, index_body, page_body

BASE = "https://app.mas.ng"

NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)
ROOT = Path(__file__).resolve().parents[3]


def _migration() -> ModuleType:
    path = next((ROOT / "app/infrastructure/persistence/migrations/versions").glob("*_0043_seo.py"))
    spec = importlib.util.spec_from_file_location("seo_migration", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_seed_and_the_fallback_say_the_same_thing() -> None:
    m = _migration()
    site = default_site()
    assert site.site_name == m._NAME
    assert site.default_description == m._DESCRIPTION
    assert list(site.default_keywords) == m._KEYWORDS
    assert site.organization.logo_url == m._ORGANIZATION["logo_url"]
    seeded = {
        path: (title, description, tenths)
        for _, app, path, title, description, _f, tenths in m._PAGES
        if app == "school_app"
    }
    school = default_school_pages()
    assert set(school) == set(seeded) == set(SCHOOL_APP_PUBLIC_PATHS)
    for path, content in school.items():
        assert (content.title, content.description, content.priority_tenths) == seeded[path]


def test_school_app_pages_are_limited_to_its_public_pages() -> None:
    page = PageSeo.create(
        id=uuid4(),
        app=SeoApp.SCHOOL_APP,
        path="/sign-in/",
        content=PageContent.build(title="Sign in"),
        actor_id=uuid4(),
        now=NOW,
    )
    assert page.path == "/sign-in"
    assert page.slug == "sign-in"
    page.ensure_deletable(expected_version=1)
    for path in ("/", "/fees", "/pricing"):
        with pytest.raises(ValidationFailed):
            PageSeo.create(
                id=uuid4(),
                app=SeoApp.SCHOOL_APP,
                path=path,
                content=PageContent.build(title="Private"),
                actor_id=uuid4(),
                now=NOW,
            )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("/", "/"), ("/pricing", "/pricing"), ("/pricing/", "/pricing"), ("/a-b/c1", "/a-b/c1")],
)
def test_page_paths(raw: str, expected: str) -> None:
    assert page_path(raw) == expected


@pytest.mark.parametrize(
    "raw", ["", "pricing", "/Pricing", "/a//b", "/a?b", "/a#b", "/-a", "/a_b", "/" + "a" * 200]
)
def test_bad_page_paths(raw: str) -> None:
    with pytest.raises(ValidationFailed):
        page_path(raw)


@pytest.mark.parametrize(
    "raw",
    [
        "http://mas.ng/x.png",
        "javascript:alert(1)",
        "https://user:pw@mas.ng/x.png",
        "https://mas.ng:8443/x.png",
        "https://localhost/x.png",
        "//evil.example/x.png",
        "/a b.png",
        "data:image/png;base64,AAAA",
    ],
)
def test_unsafe_addresses_are_refused(raw: str) -> None:
    with pytest.raises(ValidationFailed):
        url(raw, field="og_image_url")


def test_addresses() -> None:
    assert url("", field="x") == ""
    assert url(" https://cdn.mas.ng/og.png ", field="x") == "https://cdn.mas.ng/og.png"
    assert url("/og/home.png", field="x") == "/og/home.png"
    with pytest.raises(ValidationFailed):
        url("/og/home.png", field="x", allow_relative=False)


def test_keywords_are_trimmed_and_deduplicated() -> None:
    assert keywords([" Report cards ", "report  cards", "", "CBT"]) == ("Report cards", "CBT")
    with pytest.raises(ValidationFailed):
        keywords([f"k{i}" for i in range(31)])


def test_organization() -> None:
    org = Organization.of(
        name=" MA-SMS ",
        email="Hello@MAS.ng",
        phone="+234  803 555 0101",
        same_as=["https://x.com/masms", "https://x.com/masms"],
    )
    assert org.name == "MA-SMS"
    assert org.email == "hello@mas.ng"
    assert org.phone == "+234 803 555 0101"
    assert org.same_as == ("https://x.com/masms",)
    with pytest.raises(ValidationFailed):
        Organization.of(name="MA-SMS", same_as=["/relative"])
    with pytest.raises(ValidationFailed):
        Organization.of(name="MA-SMS", phone="call me")


def test_page_content_rules() -> None:
    content = PageContent.build(title="  Register  ", priority=0.8)
    assert content.title == "Register"
    assert content.priority_tenths == 8
    for bad in (
        {"priority": 1.1},
        {"priority": 0.25},
        {"change_frequency": "fortnightly"},
        {"twitter_card": "player"},
        {"index": False, "in_sitemap": True},
    ):
        with pytest.raises(ValidationFailed):
            PageContent.build(title="Pricing", **bad)  # type: ignore[arg-type]
    with pytest.raises(ValidationFailed):
        PageContent.build(title="   ")


def _page(path: str = "/register", **content: object) -> PageSeo:
    return PageSeo.create(
        id=uuid4(),
        path=path,
        content=PageContent.build(title="Register", **content),  # type: ignore[arg-type]
        actor_id=uuid4(),
        now=NOW,
    )


def test_versions_stop_lost_updates() -> None:
    page = _page()
    revised = page.revise(
        PageContent.build(title="Plans"), expected_version=1, actor_id=uuid4(), now=NOW
    )
    assert revised.version == 2
    with pytest.raises(Conflict) as stale:
        revised.revise(
            PageContent.build(title="Old"), expected_version=1, actor_id=uuid4(), now=NOW
        )
    assert stale.value.code == "stale_version"
    with pytest.raises(Conflict):
        revised.ensure_deletable(expected_version=1)

    site = default_site()
    changed = site.revise(site, expected_version=1, actor_id=uuid4(), now=NOW)
    assert changed.version == 2
    with pytest.raises(Conflict):
        changed.revise(site, expected_version=1, actor_id=uuid4(), now=NOW)


def _hidden(site: SiteSettings) -> SiteSettings:
    """A copy of the settings with search engines turned away."""
    values = {f: getattr(site, f) for f in site.__dataclass_fields__}
    return SiteSettings.build(**{**values, "indexing_enabled": False})


def test_the_seo_block_applies_fallbacks() -> None:
    site = default_site()
    page = _page(og_title="Start your free trial", og_image_alt="")
    body = page_body(site, page, base=BASE, trial_days=30)
    assert body["data"] == {
        "slug": "register",
        "path": "/register",
        "url": f"{BASE}/register",
        "trialDays": 30,
    }
    seo = body["seo"]
    assert seo["metaTitle"] == "Register"
    assert seo["metaDescription"] == site.default_description
    assert seo["keywords"] == list(site.default_keywords)
    assert seo["canonicalUrl"] == f"{BASE}/register"
    assert seo["ogTitle"] == "Start your free trial"
    assert seo["twitterTitle"] == "Start your free trial"
    assert seo["ogImage"] is None
    assert seo["ogImageAlt"] == site.default_og_image_alt
    assert seo["noIndex"] is False
    assert seo["verification"] == {"google": None, "bing": None}
    assert seo["updatedAt"] == NOW.isoformat()

    sign_in = page_body(site, _page("/sign-in"), base=BASE, trial_days=30)
    assert "trialDays" not in sign_in["data"]

    moved = _page(canonical_url="/register", og_image_url="https://cdn.mas.ng/og.png")
    seo = page_body(site, moved, base=BASE, trial_days=30)["seo"]
    assert seo["canonicalUrl"] == f"{BASE}/register"
    assert seo["ogImage"] == "https://cdn.mas.ng/og.png"


def test_the_schema_is_valid_json_ld_built_from_settings() -> None:
    site = default_site()
    graph = page_body(site, _page(), base=BASE, trial_days=30)["seo"]["schema"]
    assert graph["@context"] == "https://schema.org"
    org, app, web_page = graph["@graph"]
    assert org == {
        "@type": "Organization",
        "@id": f"{BASE}/#organization",
        "name": "MA-SMS",
        "logo": f"{BASE}/ma-sms-logo.png",
    }
    assert app["@type"] == "SoftwareApplication"
    assert app["installUrl"] == f"{BASE}/register"
    assert app["publisher"] == {"@id": f"{BASE}/#organization"}
    assert web_page["@id"] == f"{BASE}/register#webpage"
    assert web_page["inLanguage"] == "en-NG"
    assert web_page["dateModified"] == NOW.isoformat()


def test_the_switch_hides_every_page() -> None:
    hidden = _hidden(default_site())
    seo = page_body(hidden, _page(), base=BASE, trial_days=30)["seo"]
    assert seo["noIndex"] is True
    assert seo["noFollow"] is True
    index = index_body(hidden, [_page()], base=BASE)
    assert index["data"]["indexingEnabled"] is False
    assert index["data"]["pages"][0]["noIndex"] is True
    assert index["data"]["pages"][0]["inSitemap"] is False


def test_the_index_lists_pages_in_path_order() -> None:
    pages = [_page("/sign-in", priority=0.6), _page("/register", priority=0.9)]
    data = index_body(default_site(), pages, base=BASE)["data"]
    assert data["baseUrl"] == BASE
    assert [(p["slug"], p["priority"], p["inSitemap"]) for p in data["pages"]] == [
        ("register", 0.9, True),
        ("sign-in", 0.6, True),
    ]


def test_etag_changes_with_content_only() -> None:
    a = page_body(default_site(), _page(), base=BASE, trial_days=30)
    b = page_body(default_site(), _page(), base=BASE, trial_days=30)
    assert etag_for({"x": 1, "y": [1, 2]}) == etag_for({"y": [1, 2], "x": 1})
    assert etag_for(a) == etag_for(b)  # page ids are not part of the public answer
    assert etag_for(a) != etag_for(page_body(default_site(), _page(), base=BASE, trial_days=14))
