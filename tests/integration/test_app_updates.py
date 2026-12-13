"""Over-the-air app updates end to end: CI publishes, phones fetch, rollback, and refusals."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from pydantic import SecretStr

from app.infrastructure.config.settings import Settings
from app.infrastructure.security.update_signatures import CertificateSignatureVerifier
from tests.fakes.update_signing import manifest, rollback, signing_key

pytestmark = pytest.mark.integration

TOKEN = "publish-token-" + "x" * 40
BASE = "http://test"
UPDATES = "/api/v1/app-updates"
CI = {"authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def settings(settings: Settings) -> Settings:
    return settings.model_copy(
        update={
            "app_updates_certificate_pem": signing_key().certificate_pem,
            "app_updates_publish_token": SecretStr(TOKEN),
        }
    )


def _phone(platform: str = "android", runtime: str = "1.0.0", **extra: str) -> dict[str, str]:
    return {
        "expo-protocol-version": "1",
        "expo-platform": platform,
        "expo-runtime-version": runtime,
        "expo-expect-signature": 'sig, keyid="main", alg="rsa-v1_5-sha256"',
        "accept": "multipart/mixed,application/expo+json,application/json",
        **extra,
    }


def _parts(r: httpx.Response) -> dict[str, tuple[dict[str, str], str]]:
    """The named parts of a multipart/mixed response: (headers, body)."""
    m = re.search(r"boundary=(\S+)", r.headers["content-type"])
    assert m, r.headers["content-type"]
    boundary = m.group(1)
    text = r.content.decode("utf-8")
    assert text.endswith(f"--{boundary}--\r\n")
    out: dict[str, tuple[dict[str, str], str]] = {}
    for chunk in text.split(f"--{boundary}")[1:-1]:
        head, body = chunk.lstrip("\r\n").split("\r\n\r\n", 1)
        headers = dict(line.split(": ", 1) for line in head.split("\r\n"))
        headers = {k.lower(): v for k, v in headers.items()}
        name = re.search(r'name="([^"]+)"', headers["content-disposition"])
        assert name
        out[name.group(1)] = (headers, body.removesuffix("\r\n"))
    return out


def _verify(body: str, header: str) -> bool:
    raw = base64.b64decode(header.split('"')[1])
    return CertificateSignatureVerifier(signing_key().certificate_pem).verify(body, raw)


async def _upload(client: httpx.AsyncClient, data: bytes, ctype: str) -> None:
    r = await client.put(
        f"{UPDATES}/assets/{hashlib.sha256(data).hexdigest()}",
        content=data,
        headers={**CI, "content-type": ctype},
    )
    assert r.status_code == 204, r.text


async def _publish(
    client: httpx.AsyncClient, body: str, *, kind: str = "update", signature: str | None = None
) -> httpx.Response:
    return await client.post(
        UPDATES,
        headers=CI,
        json={
            "platform": "android",
            "runtime_version": "1.0.0",
            "kind": kind,
            "body": body,
            "signature": signature or signing_key().sign(body),
            "message": "  Fix the  results screen ",
        },
    )


async def test_ci_publishes_and_phones_get_the_signed_update(client: httpx.AsyncClient) -> None:
    # Nothing published yet.
    r = await client.get(f"{UPDATES}/manifest", headers=_phone())
    assert r.status_code == 204
    assert r.headers["expo-protocol-version"] == "1"

    bundle, image = b"var app = 1;" * 100, b"\x89PNG fake image"
    body = manifest(BASE, "1.0.0", bundle, (image,))
    hashes = [hashlib.sha256(x).hexdigest() for x in (bundle, image)]

    # CI asks what's missing, and can't publish before uploading.
    r = await client.post(f"{UPDATES}/assets/check", headers=CI, json={"hashes": hashes})
    assert r.json() == {"missing": hashes}
    r = await _publish(client, body)
    assert r.status_code == 422
    assert r.json()["code"] == "assets_missing"

    await _upload(client, bundle, "application/javascript")
    await _upload(client, image, "image/png")
    await _upload(client, image, "image/png")  # again: a no-op
    r = await client.post(f"{UPDATES}/assets/check", headers=CI, json={"hashes": hashes})
    assert r.json() == {"missing": []}

    r = await _publish(client, body)
    assert r.status_code == 201, r.text
    published = r.json()
    assert published["id"] == json.loads(body)["id"]
    assert published["message"] == "Fix the results screen"
    r = await _publish(client, body)
    assert r.status_code == 409

    # The phone gets the manifest byte for byte, with a signature its certificate accepts.
    r = await client.get(f"{UPDATES}/manifest", headers=_phone())
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "private, max-age=0"
    assert r.headers["expo-sfv-version"] == "0"
    parts = _parts(r)
    headers, served = parts["manifest"]
    assert served == body
    assert _verify(served, headers["expo-signature"])
    assert json.loads(parts["extensions"][1]) == {"assetRequestHeaders": {}}

    # ... and its files.
    url = json.loads(served)["launchAsset"]["url"].removeprefix(BASE)
    r = await client.get(url)
    assert r.status_code == 200
    assert r.content == bundle
    assert r.headers["content-type"].startswith("application/javascript")
    assert "immutable" in r.headers["cache-control"]

    # A phone that runs it already gets nothing; other runtimes and platforms get nothing.
    r = await client.get(
        f"{UPDATES}/manifest", headers=_phone(**{"expo-current-update-id": published["id"]})
    )
    assert r.status_code == 204
    assert (
        await client.get(f"{UPDATES}/manifest", headers=_phone(runtime="2.0.0"))
    ).status_code == 204
    assert (await client.get(f"{UPDATES}/manifest", headers=_phone("ios"))).status_code == 204

    # A client that only takes JSON gets the manifest with the signature as a header.
    r = await client.get(f"{UPDATES}/manifest", headers=_phone(accept="application/json"))
    assert r.status_code == 200
    assert r.text == body
    assert _verify(r.text, r.headers["expo-signature"])

    # Rollback: phones are told to go back to the code they were installed with.
    directive = rollback()
    r = await _publish(client, directive, kind="rollback")
    assert r.status_code == 201, r.text
    r = await client.get(f"{UPDATES}/manifest", headers=_phone())
    headers, served = _parts(r)["directive"]
    assert served == directive
    assert _verify(served, headers["expo-signature"])
    r = await client.get(f"{UPDATES}/manifest", headers=_phone(accept="application/json"))
    assert r.status_code == 406

    # Publishing again moves phones forward.
    later = manifest(
        BASE, "1.0.0", bundle, (image,), created_at=datetime.now(UTC) + timedelta(seconds=1)
    )
    assert (await _publish(client, later)).status_code == 201
    r = await client.get(f"{UPDATES}/manifest", headers=_phone())
    assert _parts(r)["manifest"][1] == later

    r = await client.get(UPDATES, headers=CI, params={"platform": "android"})
    assert [i["kind"] for i in r.json()["items"]] == ["update", "rollback", "update"]


async def test_publishing_refuses_bad_tokens_signatures_and_files(
    client: httpx.AsyncClient,
) -> None:
    for headers in ({}, {"authorization": "Bearer wrong"}, {"authorization": TOKEN}):
        r = await client.get(UPDATES, headers=headers)
        assert r.status_code == 401, headers
        r = await client.put(f"{UPDATES}/assets/{'0' * 64}", content=b"x", headers=headers)
        assert r.status_code == 401

    bundle = b"bundle"
    await _upload(client, bundle, "application/javascript")
    body = manifest(BASE, "1.0.0", bundle)
    # Signed with another key, or the body changed after signing.
    r = await _publish(client, body, signature=signing_key("intruder").sign(body))
    assert r.json()["code"] == "signature_invalid"
    r = await _publish(client, body + " ", signature=signing_key().sign(body))
    assert r.json()["code"] == "signature_invalid"

    # Files must match their names and have a content type.
    r = await client.put(
        f"{UPDATES}/assets/{'0' * 64}", content=b"x", headers={**CI, "content-type": "image/png"}
    )
    assert r.json()["code"] == "asset_hash_mismatch"
    data = b"y"
    r = await client.put(
        f"{UPDATES}/assets/{hashlib.sha256(data).hexdigest()}", content=data, headers=CI
    )
    assert r.json()["code"] == "asset_type_invalid"
    assert (await client.get(f"{UPDATES}/assets/{'1' * 64}")).status_code == 404
    assert (await client.get(f"{UPDATES}/assets/nope")).status_code == 422


async def test_phones_must_speak_protocol_1(client: httpx.AsyncClient) -> None:
    headers = _phone()
    del headers["expo-protocol-version"]
    r = await client.get(f"{UPDATES}/manifest", headers=headers)
    assert r.json()["code"] == "protocol_unsupported"
    r = await client.get(f"{UPDATES}/manifest", headers=_phone("web"))
    assert r.status_code == 422
    r = await client.get(
        f"{UPDATES}/manifest",
        params={"platform": "ios", "runtime-version": "1.0.0"},
        headers={"expo-protocol-version": "1"},
    )
    assert r.status_code == 204


async def test_update_files_may_be_larger_than_other_bodies(client: httpx.AsyncClient) -> None:
    data = b"b" * (3 * 1024 * 1024)  # over the 2 MB default
    await _upload(client, data, "application/javascript")
    r = await client.post(
        f"{UPDATES}/assets/check", headers=CI, content=b"{" + b" " * (3 * 1024 * 1024) + b"}"
    )
    assert r.status_code == 413
    r = await client.put(
        f"{UPDATES}/assets/{'0' * 64}",
        headers={**CI, "content-length": str(60 * 1024 * 1024)},
        content=b"x",
    )
    assert r.status_code == 413
