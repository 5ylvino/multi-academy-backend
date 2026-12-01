"""The school app's public pages with their SEO, and the owner console's editor."""

from __future__ import annotations

from typing import Any

import asyncpg
import httpx
import pytest

from app.infrastructure.container import Container
from app.presentation.http.v1.seo.schemas import SchoolAppIndexResponse, SchoolAppPageResponse
from tests.integration.conftest import Mailbox
from tests.integration.helpers import bearer, platform_session, register_and_verify

pytestmark = pytest.mark.integration

PAGES = "/api/v1/school-app/pages"


async def _settings(client: httpx.AsyncClient, who: dict[str, Any]) -> dict[str, Any]:
    resp = await client.get("/api/v1/platform/seo", headers=bearer(who))
    assert resp.status_code == 200, resp.text
    body: dict[str, Any] = resp.json()
    return body


def _site_body(site: dict[str, Any], **changes: Any) -> dict[str, Any]:
    body = {k: v for k, v in site.items() if k not in ("updated_at", "updated_by")}
    body.update(changes)
    return body


REGISTER_CONTENT: dict[str, Any] = {
    "title": "Register your school — free trial | MA-SMS",
    "description": "Start your school's free trial of the school app built for Nigeria.",
    "keywords": ["school app", "School App", "  school portal  "],
    "change_frequency": "monthly",
    "priority": 0.9,
}
REGISTER: dict[str, Any] = {"path": "/register", **REGISTER_CONTENT}
SIGN_IN: dict[str, Any] = {"path": "/sign-in", "title": "Sign in to your school | MA-SMS"}


async def _create(client: httpx.AsyncClient, who: dict[str, Any], body: dict[str, Any]) -> Any:
    resp = await client.post("/api/v1/platform/seo/pages", headers=bearer(who), json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()


async def test_a_page_answers_its_data_and_seo_without_an_account(
    client: httpx.AsyncClient, container: Container
) -> None:
    owner = await platform_session(client, container, ["owner"])
    await _create(client, owner, REGISTER)

    first = await client.get(f"{PAGES}/register")
    assert first.status_code == 200, first.text
    body = first.json()
    SchoolAppPageResponse.model_validate(body)  # the body matches what OpenAPI promises
    base = container.settings.school_app_url.rstrip("/")
    assert body["data"] == {
        "slug": "register",
        "path": "/register",
        "url": f"{base}/register",
        "trialDays": container.settings.trial_days,
    }
    seo = body["seo"]
    assert seo["metaTitle"] == REGISTER["title"]
    assert seo["metaDescription"] == REGISTER["description"]
    assert seo["keywords"] == ["school app", "school portal"]
    assert seo["canonicalUrl"] == f"{base}/register"
    assert seo["ogImage"] is None  # no image set: the school app uses its generated card
    assert seo["ogTitle"] == seo["metaTitle"]  # fallbacks are applied
    assert seo["twitterDescription"] == seo["metaDescription"]
    assert seo["noIndex"] is False
    assert seo["noFollow"] is False

    schema = seo["schema"]
    assert schema["@context"] == "https://schema.org"
    types = [node["@type"] for node in schema["@graph"]]
    assert types == ["Organization", "SoftwareApplication", "WebPage"]
    app = schema["@graph"][1]
    assert app["installUrl"] == f"{base}/register"
    assert app["applicationCategory"] == "EducationalApplication"
    page = schema["@graph"][2]
    assert page["url"] == f"{base}/register"
    assert page["inLanguage"] == "en-NG"

    assert "public" in first.headers["cache-control"]
    assert "s-maxage=300" in first.headers["cache-control"]
    etag = first.headers["etag"]
    again = await client.get(f"{PAGES}/register", headers={"If-None-Match": etag})
    assert again.status_code == 304
    assert again.headers["etag"] == etag
    weak = await client.get(f"{PAGES}/register", headers={"If-None-Match": f'W/{etag}, "x"'})
    assert weak.status_code == 304
    stale = await client.get(f"{PAGES}/register", headers={"If-None-Match": '"nope"'})
    assert stale.status_code == 200

    # A page without settings stays out of search; anything else isn't a public page.
    assert (await client.get(f"{PAGES}/sign-in")).status_code == 404
    assert (await client.get(f"{PAGES}/dashboard")).status_code == 422


async def test_the_index_feeds_robots_and_the_sitemap(
    client: httpx.AsyncClient, container: Container
) -> None:
    empty = await client.get(PAGES)
    assert empty.status_code == 200, empty.text
    assert empty.json()["data"]["pages"] == []

    owner = await platform_session(client, container, ["owner"])
    await _create(client, owner, REGISTER)
    sign_in = await _create(
        client, owner, {**SIGN_IN, "index": False, "in_sitemap": False, "priority": 0.6}
    )
    resp = await client.get(PAGES)
    body = resp.json()
    SchoolAppIndexResponse.model_validate(body)
    data = body["data"]
    assert data["indexingEnabled"] is True
    assert data["baseUrl"] == container.settings.school_app_url.rstrip("/")
    assert [(p["slug"], p["noIndex"], p["inSitemap"]) for p in data["pages"]] == [
        ("register", False, True),
        ("sign-in", True, False),
    ]
    assert data["pages"][0]["changeFrequency"] == "monthly"
    assert data["pages"][0]["priority"] == 0.9
    assert resp.headers["etag"] != empty.headers["etag"]

    assert (await client.get(f"{PAGES}/sign-in")).json()["seo"]["noIndex"] is True
    assert "trialDays" not in (await client.get(f"{PAGES}/sign-in")).json()["data"]

    # Hiding the school app from search engines turns every page off.
    site = (await _settings(client, owner))["site"]
    hidden = await client.put(
        "/api/v1/platform/seo/site",
        headers=bearer(owner),
        json=_site_body(site, indexing_enabled=False),
    )
    assert hidden.status_code == 200, hidden.text
    data = (await client.get(PAGES)).json()["data"]
    assert data["indexingEnabled"] is False
    assert all(p["noIndex"] and not p["inSitemap"] for p in data["pages"])
    seo = (await client.get(f"{PAGES}/register")).json()["seo"]
    assert seo["noIndex"] is True
    assert seo["noFollow"] is True

    deleted = await client.delete(
        f"/api/v1/platform/seo/pages/{sign_in['id']}", headers=bearer(owner), params={"version": 1}
    )
    assert deleted.status_code == 204
    assert [p["slug"] for p in (await client.get(PAGES)).json()["data"]["pages"]] == ["register"]
    assert (await client.get(f"{PAGES}/sign-in")).status_code == 404


async def test_owner_edits_settings_and_the_pages_follow_at_once(
    client: httpx.AsyncClient, container: Container
) -> None:
    owner = await platform_session(client, container, ["owner"])
    await _create(client, owner, {"path": "/register", "title": "Register | MA-SMS"})
    before = (await client.get(f"{PAGES}/register")).headers["etag"]  # warms the cache
    site = (await _settings(client, owner))["site"]
    assert site["version"] == 1
    assert "robots_rules" not in site

    saved = await client.put(
        "/api/v1/platform/seo/site",
        headers=bearer(owner),
        json=_site_body(
            site,
            twitter_site="@masms",
            default_keywords=["school app", "School App", "report cards"],
            default_og_image_url="/og/school-app.png",
            organization={
                **site["organization"],
                "email": "Hello@MAS.ng",
                "same_as": ["https://www.linkedin.com/company/masms"],
            },
            google_site_verification="abc_DEF-123",
        ),
    )
    assert saved.status_code == 200, saved.text
    site = saved.json()
    assert site["version"] == 2
    assert site["default_keywords"] == ["school app", "report cards"]
    assert site["organization"]["email"] == "hello@mas.ng"
    assert site["updated_by"] is not None

    public = await client.get(f"{PAGES}/register")
    assert public.headers["etag"] != before
    seo = public.json()["seo"]
    base = container.settings.school_app_url.rstrip("/")
    # The page has no description or keywords of its own, so it takes the settings'.
    assert seo["keywords"] == ["school app", "report cards"]
    assert seo["metaDescription"] == site["default_description"]
    assert seo["ogImage"] == f"{base}/og/school-app.png"
    assert seo["twitterSite"] == "@masms"
    assert seo["verification"] == {"google": "abc_DEF-123", "bing": None}
    org = seo["schema"]["@graph"][0]
    assert org["email"] == "hello@mas.ng"
    assert org["sameAs"] == ["https://www.linkedin.com/company/masms"]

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
        ({"google_site_verification": '<meta name="x">'}, "google_site_verification"),
    ):
        resp = await client.put(
            "/api/v1/platform/seo/site", headers=bearer(owner), json=_site_body(site, **bad)
        )
        assert resp.status_code == 422, (bad, resp.text)
        assert resp.json()["details"]["field"] == field, bad


async def test_only_the_public_pages_can_be_managed(
    client: httpx.AsyncClient, container: Container
) -> None:
    owner = await platform_session(client, container, ["owner"])
    page = await _create(client, owner, REGISTER)
    assert page["app"] == "school_app"
    assert page["keywords"] == ["school app", "school portal"]
    assert page["version"] == 1

    duplicate = await client.post(
        "/api/v1/platform/seo/pages", headers=bearer(owner), json=REGISTER
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["code"] == "seo_page_exists"
    # Everything else in the school app needs an account, so it can't be listed.
    for bad in (
        {"path": "/"},
        {"path": "/fees"},
        {"path": "/pricing"},
        {"app": "website"},
        {"faq": [{"question": "Q?", "answer": "A"}]},
        {"index": False, "in_sitemap": True},
        {"priority": 0.55},
        {"canonical_url": "javascript:alert(1)"},
    ):
        resp = await client.post(
            "/api/v1/platform/seo/pages",
            headers=bearer(owner),
            json={**SIGN_IN, **bad},
        )
        assert resp.status_code == 422, (bad, resp.text)

    updated = await client.put(
        f"/api/v1/platform/seo/pages/{page['id']}",
        headers=bearer(owner),
        json={**REGISTER_CONTENT, "version": 1, "canonical_url": "https://app.mas.ng/register"},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["version"] == 2
    again = await client.put(
        f"/api/v1/platform/seo/pages/{page['id']}",
        headers=bearer(owner),
        json={**REGISTER_CONTENT, "version": 1},
    )
    assert again.status_code == 409
    seo = (await client.get(f"{PAGES}/register")).json()["seo"]
    assert seo["canonicalUrl"] == "https://app.mas.ng/register"

    trail = await client.get(
        "/api/v1/platform/audit-events", headers=bearer(owner), params={"console_only": "true"}
    )
    assert trail.status_code == 200, trail.text
    actions = [e["action"] for e in trail.json()["items"]]
    for action in ("seo.page_created", "seo.page_updated"):
        assert action in actions, action
    labelled = next(e for e in trail.json()["items"] if e["action"] == "seo.page_updated")
    assert labelled["label"] == "Changed a school app page's search settings"
    assert labelled["details"]["changes"]["canonical_url"] == {
        "from": "",
        "to": "https://app.mas.ng/register",
    }


async def test_auditors_read_and_schools_are_kept_out(
    client: httpx.AsyncClient, container: Container, mailbox: Mailbox, app_dsn: str
) -> None:
    auditor = await platform_session(client, container, ["auditor"])
    site = (await _settings(client, auditor))["site"]
    refused = await client.put(
        "/api/v1/platform/seo/site", headers=bearer(auditor), json=_site_body(site)
    )
    assert refused.status_code == 403
    refused = await client.post(
        "/api/v1/platform/seo/pages", headers=bearer(auditor), json=REGISTER
    )
    assert refused.status_code == 403

    school = await register_and_verify(client, container, mailbox, slug="seo-nosy", email="h@n.ng")
    blocked = await client.get("/api/v1/platform/seo", headers=bearer(school))
    assert blocked.status_code in (401, 403)

    # Row security: the school-facing role reads the public metadata but can't change it, even
    # when something sets the bypass setting.
    owner = await platform_session(client, container, ["owner"])
    await _create(client, owner, REGISTER)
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
