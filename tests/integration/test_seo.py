"""The public website's search and social metadata, and the owner console's editor."""

from __future__ import annotations

from typing import Any

import asyncpg
import httpx
import pytest

from app.infrastructure.container import Container
from app.presentation.http.v1.seo.schemas import PublicSeoResponse
from tests.integration.conftest import Mailbox
from tests.integration.helpers import bearer, platform_session, register_and_verify

pytestmark = pytest.mark.integration


async def _settings(client: httpx.AsyncClient, who: dict[str, Any]) -> dict[str, Any]:
    resp = await client.get("/api/v1/platform/seo", headers=bearer(who))
    assert resp.status_code == 200, resp.text
    body: dict[str, Any] = resp.json()
    return body


def _site_body(site: dict[str, Any], **changes: Any) -> dict[str, Any]:
    body = {k: v for k, v in site.items() if k not in ("updated_at", "updated_by")}
    body.update(changes)
    return body


PRICING_CONTENT: dict[str, Any] = {
    "title": "Pricing | MA-SMS",
    "description": "Simple per-student pricing for Nigerian schools, billed each term.",
    "keywords": ["school software price", "School software price", "  per student  "],
    "faq": [
        {"question": "Is there a free trial?", "answer": "Yes. Every school starts on a trial."},
        {"question": "How are we billed?", "answer": "Per term, by the number of students."},
    ],
    "change_frequency": "monthly",
    "priority": 0.8,
}
PRICING: dict[str, Any] = {"path": "/pricing/", **PRICING_CONTENT}


async def test_public_document_needs_no_account_and_revalidates(
    client: httpx.AsyncClient, container: Container
) -> None:
    first = await client.get("/api/v1/seo")
    assert first.status_code == 200, first.text
    doc = first.json()
    PublicSeoResponse.model_validate(doc)  # the body matches what OpenAPI promises
    assert doc["site"]["short_name"] == "MA-SMS"
    assert "Nigerian schools" in doc["site"]["description"]
    [home] = doc["pages"]
    assert home["path"] == "/"
    assert home["robots"] == {"index": True, "follow": True}
    assert home["sitemap"]["include"] is True
    assert home["sitemap"]["priority"] == 1.0
    # Fallbacks are applied: the social cards reuse the page's title and description.
    assert home["open_graph"]["title"] == home["title"]
    assert home["twitter"]["description"] == home["description"]
    assert doc["site"]["robots_rules"][0]["disallow"] == ["/api/", "/login", "/register"]

    assert "public" in first.headers["cache-control"]
    assert "s-maxage=300" in first.headers["cache-control"]
    etag = first.headers["etag"]
    again = await client.get("/api/v1/seo", headers={"If-None-Match": etag})
    assert again.status_code == 304
    assert again.headers["etag"] == etag
    weak = await client.get("/api/v1/seo", headers={"If-None-Match": f'W/{etag}, "other"'})
    assert weak.status_code == 304
    stale = await client.get("/api/v1/seo", headers={"If-None-Match": '"nope"'})
    assert stale.status_code == 200


async def test_owner_edits_the_site_and_the_public_document_follows_at_once(
    client: httpx.AsyncClient, container: Container
) -> None:
    before = (await client.get("/api/v1/seo")).headers["etag"]  # warms the cache
    owner = await platform_session(client, container, ["owner"])
    site = (await _settings(client, owner))["site"]
    assert site["version"] == 1

    saved = await client.put(
        "/api/v1/platform/seo/site",
        headers=bearer(owner),
        json=_site_body(
            site,
            tagline="Run your whole school in one place.",
            twitter_site="@masms",
            default_keywords=["school software", "School Software", "report cards"],
            organization={
                **site["organization"],
                "email": "Hello@MAS.ng",
                "same_as": ["https://www.linkedin.com/company/masms"],
            },
            robots_rules=[
                {"user_agent": "*", "allow": ["/"], "disallow": ["/api/"]},
                {"user_agent": "GPTBot", "disallow": ["/"]},
            ],
            google_site_verification="abc_DEF-123",
        ),
    )
    assert saved.status_code == 200, saved.text
    site = saved.json()
    assert site["version"] == 2
    assert site["default_keywords"] == ["school software", "report cards"]
    assert site["organization"]["email"] == "hello@mas.ng"
    assert site["updated_by"] is not None

    public = await client.get("/api/v1/seo")
    assert public.headers["etag"] != before
    doc = public.json()
    assert doc["site"]["tagline"] == "Run your whole school in one place."
    assert doc["site"]["verification"]["google"] == "abc_DEF-123"
    assert [r["user_agent"] for r in doc["site"]["robots_rules"]] == ["*", "GPTBot"]
    # The home page has no keywords of its own, so it takes the site's.
    assert doc["pages"][0]["keywords"] == ["school software", "report cards"]

    # Someone saving from an older copy is told, not silently overwritten.
    stale = await client.put(
        "/api/v1/platform/seo/site",
        headers=bearer(owner),
        json=_site_body(site, version=1, tagline="Older edit"),
    )
    assert stale.status_code == 409
    assert stale.json()["code"] == "stale_version"

    for bad, field in (
        ({"twitter_site": "masms"}, "twitter_site"),
        ({"default_og_image_url": "http://insecure.example/og.png"}, "default_og_image_url"),
        ({"default_og_image_url": "//evil.example/og.png"}, "default_og_image_url"),
        ({"robots_rules": [{"user_agent": "*"}, {"user_agent": "*"}]}, "robots_rules"),
        ({"robots_rules": [{"user_agent": "*", "disallow": ["api"]}]}, "robots_rules"),
        ({"google_site_verification": '<meta name="x">'}, "google_site_verification"),
    ):
        resp = await client.put(
            "/api/v1/platform/seo/site", headers=bearer(owner), json=_site_body(site, **bad)
        )
        assert resp.status_code == 422, (bad, resp.text)
        assert resp.json()["details"]["field"] == field, bad


async def test_pages_with_faq_sitemap_hints_and_the_indexing_switch(
    client: httpx.AsyncClient, container: Container
) -> None:
    owner = await platform_session(client, container, ["owner"])
    created = await client.post("/api/v1/platform/seo/pages", headers=bearer(owner), json=PRICING)
    assert created.status_code == 201, created.text
    page = created.json()
    assert page["path"] == "/pricing"  # trailing slash dropped
    assert page["keywords"] == ["school software price", "per student"]
    assert page["version"] == 1

    duplicate = await client.post("/api/v1/platform/seo/pages", headers=bearer(owner), json=PRICING)
    assert duplicate.status_code == 409
    assert duplicate.json()["code"] == "seo_page_exists"
    for bad in (
        {"path": "/Pricing"},
        {"path": "pricing"},
        {"path": "/a?b=1"},
        {"index": False, "in_sitemap": True},
        {"priority": 0.55},
        {"canonical_url": "javascript:alert(1)"},
        {"faq": [{"question": "Same?", "answer": "A"}, {"question": "same?", "answer": "B"}]},
    ):
        resp = await client.post(
            "/api/v1/platform/seo/pages",
            headers=bearer(owner),
            json={**PRICING, "path": "/other", **bad},
        )
        assert resp.status_code == 422, (bad, resp.text)

    doc = (await client.get("/api/v1/seo")).json()
    assert [p["path"] for p in doc["pages"]] == ["/", "/pricing"]
    pricing = doc["pages"][1]
    assert pricing["faq"][0]["question"] == "Is there a free trial?"
    assert pricing["sitemap"] == {"include": True, "change_frequency": "monthly", "priority": 0.8}
    assert pricing["open_graph"]["image_alt"]  # falls back to the site's alt text

    updated = await client.put(
        f"/api/v1/platform/seo/pages/{page['id']}",
        headers=bearer(owner),
        json={**PRICING_CONTENT, "version": 1, "index": False, "in_sitemap": False, "faq": []},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["version"] == 2
    again = await client.put(
        f"/api/v1/platform/seo/pages/{page['id']}",
        headers=bearer(owner),
        json={**PRICING_CONTENT, "version": 1},
    )
    assert again.status_code == 409

    pricing = (await client.get("/api/v1/seo")).json()["pages"][1]
    assert pricing["robots"]["index"] is False
    assert pricing["sitemap"]["include"] is False
    assert pricing["faq"] == []

    # Hiding the whole site turns every page off for search engines, home included.
    site = (await _settings(client, owner))["site"]
    hidden = await client.put(
        "/api/v1/platform/seo/site",
        headers=bearer(owner),
        json=_site_body(site, indexing_enabled=False),
    )
    assert hidden.status_code == 200, hidden.text
    home = (await client.get("/api/v1/seo")).json()["pages"][0]
    assert home["robots"] == {"index": False, "follow": False}
    assert home["sitemap"]["include"] is False

    deleted = await client.delete(
        f"/api/v1/platform/seo/pages/{page['id']}", headers=bearer(owner), params={"version": 2}
    )
    assert deleted.status_code == 204
    missing = await client.delete(
        f"/api/v1/platform/seo/pages/{page['id']}", headers=bearer(owner), params={"version": 2}
    )
    assert missing.status_code == 404
    assert [p["path"] for p in (await client.get("/api/v1/seo")).json()["pages"]] == ["/"]

    # The home page always exists: it can be created once if missing, never deleted.
    home_created = await client.post(
        "/api/v1/platform/seo/pages",
        headers=bearer(owner),
        json={"path": "/", "title": "MA-SMS", "priority": 1.0},
    )
    assert home_created.status_code == 201, home_created.text
    refused = await client.delete(
        f"/api/v1/platform/seo/pages/{home_created.json()['id']}",
        headers=bearer(owner),
        params={"version": 1},
    )
    assert refused.status_code == 422
    noindex_home = await client.put(
        f"/api/v1/platform/seo/pages/{home_created.json()['id']}",
        headers=bearer(owner),
        json={"version": 1, "title": "MA-SMS", "index": False, "in_sitemap": False},
    )
    assert noindex_home.status_code == 422

    trail = await client.get(
        "/api/v1/platform/audit-events", headers=bearer(owner), params={"console_only": "true"}
    )
    assert trail.status_code == 200, trail.text
    actions = [e["action"] for e in trail.json()["items"]]
    for action in ("seo.page_created", "seo.page_updated", "seo.page_deleted", "seo.site_updated"):
        assert action in actions, action
    labelled = next(e for e in trail.json()["items"] if e["action"] == "seo.page_updated")
    assert labelled["label"] == "Changed a website page's search settings"
    assert labelled["details"]["changes"]["index"] == {"from": True, "to": False}


async def test_auditors_read_and_schools_are_kept_out(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox, app_dsn: str
) -> None:
    auditor = await platform_session(client, container, ["auditor"])
    site = (await _settings(client, auditor))["site"]
    refused = await client.put(
        "/api/v1/platform/seo/site", headers=bearer(auditor), json=_site_body(site)
    )
    assert refused.status_code == 403
    refused = await client.post("/api/v1/platform/seo/pages", headers=bearer(auditor), json=PRICING)
    assert refused.status_code == 403

    school = await register_and_verify(client, container, mailbox, slug="seo-nosy", email="h@n.ng")
    blocked = await client.get("/api/v1/platform/seo", headers=bearer(school))
    assert blocked.status_code in (401, 403)

    # Row security: the school-facing role reads the public metadata but can't change it, even
    # when something sets the bypass setting.
    owner = await platform_session(client, container, ["owner"])
    await client.post("/api/v1/platform/seo/pages", headers=bearer(owner), json=PRICING)
    conn = await asyncpg.connect(app_dsn)
    try:
        assert await conn.fetchval("SELECT count(*) FROM seo_pages") == 1
        async with conn.transaction():
            await conn.execute("SELECT set_config('app.rls_bypass', 'on', true)")
            changed = await conn.execute("UPDATE seo_pages SET title = 'Hacked'")
            assert changed == "UPDATE 0"
            removed = await conn.execute("DELETE FROM seo_pages")
            assert removed == "DELETE 0"
        with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError):
            await conn.execute(
                "INSERT INTO seo_site_settings (id, site_name, short_name, default_description,"
                " organization, application_category, operating_system, updated_at)"
                " VALUES (1, 'x', 'x', 'x', '{}', 'X', 'Web', now())"
            )
    finally:
        await conn.close()


async def test_school_app_sign_in_and_register_pages(
    client: httpx.AsyncClient, container: Container
) -> None:
    owner = await platform_session(client, container, ["owner"])
    register = await client.post(
        "/api/v1/platform/seo/pages",
        headers=bearer(owner),
        json={
            "app": "school_app",
            "path": "/register",
            "title": "Register your school — free trial | MA-SMS",
            "description": "Start your school's free trial.",
            "priority": 0.9,
        },
    )
    assert register.status_code == 201, register.text
    assert register.json()["app"] == "school_app"
    # The website may have its own /register page: paths are unique per app.
    website = await client.post(
        "/api/v1/platform/seo/pages",
        headers=bearer(owner),
        json={"path": "/register", "title": "Register", "index": False, "in_sitemap": False},
    )
    assert website.status_code == 201, website.text
    assert website.json()["app"] == "website"
    again = await client.post(
        "/api/v1/platform/seo/pages",
        headers=bearer(owner),
        json={"app": "school_app", "path": "/register", "title": "Again"},
    )
    assert again.status_code == 409

    # Everything else in the school app needs an account, so it can't be listed.
    for path in ("/", "/fees", "/people"):
        private = await client.post(
            "/api/v1/platform/seo/pages",
            headers=bearer(owner),
            json={"app": "school_app", "path": path, "title": "Private"},
        )
        assert private.status_code == 422, (path, private.text)
    unknown = await client.post(
        "/api/v1/platform/seo/pages",
        headers=bearer(owner),
        json={"app": "parents", "path": "/x", "title": "X"},
    )
    assert unknown.status_code == 422

    doc = (await client.get("/api/v1/seo")).json()
    PublicSeoResponse.model_validate(doc)
    assert [(p["app"], p["path"]) for p in doc["pages"]] == [
        ("website", "/"),
        ("website", "/register"),
        ("school_app", "/register"),
    ]
    school = doc["pages"][2]
    assert school["sitemap"] == {"include": True, "change_frequency": "monthly", "priority": 0.9}
    assert school["keywords"] == doc["site"]["keywords"]
    assert "school app" in doc["site"]["keywords"]

    # The school app's register page is not "the home page": it can be deleted.
    deleted = await client.delete(
        f"/api/v1/platform/seo/pages/{register.json()['id']}",
        headers=bearer(owner),
        params={"version": 1},
    )
    assert deleted.status_code == 204
