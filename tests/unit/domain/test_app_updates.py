"""Checks on app update manifests, rollbacks and signature headers before they are stored."""

from __future__ import annotations

import json
import uuid

import pytest

from app.domain.app_updates.updates import (
    asset_hash,
    check_manifest,
    check_rollback,
    hex_from_b64url,
    platform_of,
    runtime_version,
    signature_bytes,
)
from app.domain.shared.errors import ValidationFailed
from tests.fakes.update_signing import b64url_sha256, manifest, rollback

BASE = "https://api.test"


def test_platform_and_runtime_version() -> None:
    assert platform_of("ios").value == "ios"
    assert runtime_version(" 1.2.0 ") == "1.2.0"
    for bad in ("web", ""):
        with pytest.raises(ValidationFailed):
            platform_of(bad)
    for bad in ("", "1 2", "a" * 65, "../x"):
        with pytest.raises(ValidationFailed):
            runtime_version(bad)


def test_asset_hashes() -> None:
    hex64 = "ab" * 32
    assert asset_hash(hex64.upper()) == hex64
    with pytest.raises(ValidationFailed):
        asset_hash("../etc/passwd")
    data = b"hello"
    import hashlib

    assert hex_from_b64url(b64url_sha256(data)) == hashlib.sha256(data).hexdigest()
    with pytest.raises(ValidationFailed):
        hex_from_b64url("not-a-hash")


def test_signature_header_forms() -> None:
    assert signature_bytes('sig="AAEC", keyid="main"') == b"\x00\x01\x02"
    assert signature_bytes('keyid="main", sig=:AAEC:') == b"\x00\x01\x02"
    for bad in ("", 'keyid="main"', 'sig="!!"'):
        with pytest.raises(ValidationFailed):
            signature_bytes(bad)


def test_a_good_manifest_lists_its_assets() -> None:
    uid = uuid.uuid4()
    text = manifest(BASE, "1.0.0", b"bundle", (b"img1", b"img2"), update_id=uid)
    checked = check_manifest(text, runtime="1.0.0")
    assert checked.id == uid
    assert len(checked.assets) == 3
    assert checked.created_at.tzinfo is not None


def _edit(text: str, path: tuple[str | int, ...], value: object) -> str:
    doc = json.loads(text)
    target = doc
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    return json.dumps(doc)


@pytest.mark.parametrize(
    ("path", "value", "code"),
    [
        (("runtimeVersion",), "2.0.0", "manifest_runtime_mismatch"),
        (("id",), "nope", "manifest_invalid"),
        (("createdAt",), "2026-01-01T00:00:00", "manifest_invalid"),
        (("assets",), "x", "manifest_invalid"),
        (("launchAsset", "url"), "https://evil.test/x.js", "manifest_invalid"),
        (("launchAsset", "url"), "ftp://api.test/api/v1/app-updates/assets/00", "manifest_invalid"),
        (("launchAsset", "key"), "../x", "manifest_invalid"),
        (("launchAsset", "contentType"), "bad type", "manifest_invalid"),
        (("launchAsset", "fileExtension"), "bundle", "manifest_invalid"),
        (("assets", 0, "hash"), "short", "manifest_invalid"),
        (("assets", 0), "not an object", "manifest_invalid"),
    ],
)
def test_bad_manifests_are_refused(path: tuple[str | int, ...], value: object, code: str) -> None:
    text = _edit(manifest(BASE, "1.0.0", b"bundle", (b"img",)), path, value)
    with pytest.raises(ValidationFailed) as err:
        check_manifest(text, runtime="1.0.0")
    assert err.value.code == code


def test_a_launch_asset_url_must_name_its_own_hash() -> None:
    doc = json.loads(manifest(BASE, "1.0.0", b"bundle"))
    doc["launchAsset"]["url"] = f"{BASE}/api/v1/app-updates/assets/{'0' * 64}"
    with pytest.raises(ValidationFailed):
        check_manifest(json.dumps(doc), runtime="1.0.0")


def test_documents_must_be_json_objects_and_small() -> None:
    for bad in ("not json", "[]", json.dumps({"x": "a" * (600 * 1024)})):
        with pytest.raises(ValidationFailed):
            check_manifest(bad, runtime="1.0.0")


def test_rollbacks() -> None:
    assert check_rollback(rollback()).tzinfo is not None
    for bad in (
        json.dumps({"type": "noUpdateAvailable"}),
        json.dumps({"type": "rollBackToEmbedded"}),
        json.dumps({"type": "rollBackToEmbedded", "parameters": {"commitTime": "2026-01-01"}}),
        json.dumps({"type": "rollBackToEmbedded", "parameters": "x"}),
    ):
        with pytest.raises(ValidationFailed):
            check_rollback(bad)
