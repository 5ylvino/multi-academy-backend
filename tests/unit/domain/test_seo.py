"""Rules for the public website's search and social metadata."""

from __future__ import annotations

import importlib.util
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from uuid import uuid4

import pytest

from app.domain.seo.seo import (
    HOME_PATH,
    SCHOOL_APP_PUBLIC_PATHS,
    ChangeFrequency,
    Organization,
    PageContent,
    PageSeo,
    RobotsRule,
    SeoApp,
    default_home_content,
    default_school_pages,
    default_site,
    keywords,
    page_path,
    url,
)
from app.domain.shared.errors import Conflict, ValidationFailed
from app.use_cases.seo.seo import etag_for, public_document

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
    assert [
        {"user_agent": r.user_agent, "allow": list(r.allow), "disallow": list(r.disallow)}
        for r in site.robots_rules
    ] == m._ROBOTS
    home = default_home_content()
    assert home.title == m._NAME
    assert home.priority == 1.0
    assert home.change_frequency is ChangeFrequency.WEEKLY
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
    assert not page.is_home
    page.ensure_deletable(expected_version=1)
    for path in ("/", "/fees"):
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


def test_robots_rules() -> None:
    rule = RobotsRule.of("Googlebot", allow=["/", "/"], disallow=["/api/", "/*.pdf$"])
    assert rule.allow == ("/",)
    assert rule.disallow == ("/api/", "/*.pdf$")
    for agent in ("", "Google bot", "x" * 65):
        with pytest.raises(ValidationFailed):
            RobotsRule.of(agent)
    with pytest.raises(ValidationFailed):
        RobotsRule.of("*", disallow=["api/"])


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
    content = PageContent.build(title="  Pricing  ", priority=0.8, faq_items=[("Q?", "A\nB")])
    assert content.title == "Pricing"
    assert content.priority_tenths == 8
    assert content.faq[0].answer == "A\nB"  # answers keep their line breaks
    for bad in (
        {"priority": 1.1},
        {"priority": 0.25},
        {"change_frequency": "fortnightly"},
        {"twitter_card": "player"},
        {"index": False, "in_sitemap": True},
        {"faq_items": [("Q?", "")]},
        {"faq_items": [(f"Q{i}?", "A") for i in range(21)]},
    ):
        with pytest.raises(ValidationFailed):
            PageContent.build(title="Pricing", **bad)  # type: ignore[arg-type]
    with pytest.raises(ValidationFailed):
        PageContent.build(title="   ")


def _page(path: str = "/pricing", **content: object) -> PageSeo:
    return PageSeo.create(
        id=uuid4(),
        path=path,
        content=PageContent.build(title="Pricing", **content),  # type: ignore[arg-type]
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


def test_the_home_page_stays() -> None:
    home = _page(HOME_PATH)
    with pytest.raises(ValidationFailed):
        home.ensure_deletable(expected_version=1)
    with pytest.raises(ValidationFailed):
        home.revise(
            PageContent.build(title="Home", index=False, in_sitemap=False),
            expected_version=1,
            actor_id=uuid4(),
            now=NOW,
        )
    _page().ensure_deletable(expected_version=1)


def test_public_document_applies_fallbacks_and_the_site_switch() -> None:
    site = default_site()
    page = _page(og_title="Plans for every school", og_image_alt="")
    doc = public_document(site, [page])
    [rendered] = doc["pages"]
    assert rendered["description"] == site.default_description
    assert rendered["keywords"] == list(site.default_keywords)
    assert rendered["open_graph"]["title"] == "Plans for every school"
    assert rendered["twitter"]["title"] == "Plans for every school"
    assert rendered["open_graph"]["image_alt"] == site.default_og_image_alt
    assert rendered["sitemap"]["include"] is True
    assert doc["updated_at"] == NOW.isoformat()

    hidden = site.revise(
        type(site).build(
            **{
                **{f: getattr(site, f) for f in site.__dataclass_fields__},
                "indexing_enabled": False,
            }
        ),
        expected_version=1,
        actor_id=uuid4(),
        now=NOW,
    )
    off = public_document(hidden, [page])["pages"][0]
    assert off["robots"] == {"index": False, "follow": False}
    assert off["sitemap"]["include"] is False


def test_etag_changes_with_content_only() -> None:
    a = public_document(default_site(), [_page()])
    b = public_document(default_site(), [_page()])
    assert etag_for({"x": 1, "y": [1, 2]}) == etag_for({"y": [1, 2], "x": 1})
    assert etag_for(a) != etag_for(public_document(default_site(), []))
    assert etag_for(a) == etag_for(b)  # page ids are not part of the public document
