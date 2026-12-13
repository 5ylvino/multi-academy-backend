"""Over-the-air updates for the mobile app, served by this API under the Expo Updates protocol.

An update is the app's JavaScript bundle and its images for one platform and one runtime
version (the native build it runs on). It is built and **signed by the mobile repository's CI**
(or `npm run update:publish` there) with a private key that never reaches this server. The
server stores the signed manifest exactly as sent and serves it to phones, which refuse any
manifest whose signature doesn't match the certificate built into the app. So a leaked publish
token, or someone who breaks into the server, can't push code to phones.

A rollback is a signed ``rollBackToEmbedded`` directive: phones go back to the code they were
installed with. The newest record for a runtime version and platform wins, so publishing again
after a rollback moves phones forward.
"""

from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from app.domain.shared.errors import ValidationFailed

_RUNTIME = re.compile(r"^[0-9A-Za-z._+()-]{1,64}$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_B64URL = re.compile(r"^[A-Za-z0-9_-]{43}=?$")
_ASSET_KEY = re.compile(r"^[0-9A-Za-z._-]{1,128}$")
_EXTENSION = re.compile(r"^\.[0-9A-Za-z]{1,16}$")
_SIG = re.compile(r'(?:^|,)\s*sig\s*=\s*(?:"([A-Za-z0-9+/=]+)"|:([A-Za-z0-9+/=]+):)')
#: The manifest is what a phone downloads on every launch, so it stays small.
MAX_DOCUMENT_BYTES = 512 * 1024
MAX_ASSETS = 2000
#: Bundles are a few MB; images and fonts less.
MAX_ASSET_BYTES = 50 * 1024 * 1024
ASSET_CONTENT_TYPES = re.compile(r"^[a-z]+/[0-9a-z.+-]{1,80}$")


class UpdatePlatform(StrEnum):
    IOS = "ios"
    ANDROID = "android"


class UpdateKind(StrEnum):
    UPDATE = "update"
    ROLLBACK = "rollback"


def platform_of(value: str) -> UpdatePlatform:
    try:
        return UpdatePlatform(value)
    except ValueError:
        raise ValidationFailed(
            "Platform must be ios or android.", details={"field": "platform"}
        ) from None


def runtime_version(value: str) -> str:
    v = (value or "").strip()
    if not _RUNTIME.match(v):
        raise ValidationFailed(
            "The runtime version is not valid.", details={"field": "runtime_version"}
        )
    return v


def asset_hash(value: str) -> str:
    """An asset's SHA-256 as lowercase hex (its storage name)."""
    v = (value or "").strip().lower()
    if not _HEX64.match(v):
        raise ValidationFailed(
            "An asset is named by its SHA-256 in hex.", code="asset_hash_invalid"
        )
    return v


def hex_from_b64url(value: str) -> str:
    """The protocol's asset hash (base64url SHA-256) as hex."""
    if not isinstance(value, str) or not _B64URL.match(value):
        raise ValidationFailed(
            "An asset hash in the manifest is not valid.", code="manifest_invalid"
        )
    raw = base64.urlsafe_b64decode(value.rstrip("=") + "=")
    return raw.hex()


def signature_bytes(header: str) -> bytes:
    """The ``sig`` of an ``expo-signature`` structured header (base64, as a string or bytes)."""
    m = _SIG.search(header or "")
    if not m:
        raise ValidationFailed("The signature header has no sig.", code="signature_invalid")
    try:
        return base64.b64decode(m.group(1) or m.group(2), validate=True)
    except ValueError:
        raise ValidationFailed("The signature is not base64.", code="signature_invalid") from None


@dataclass(frozen=True, slots=True)
class ReferencedAsset:
    hex_hash: str
    url: str


def _document(text: str) -> dict[str, Any]:
    if len(text.encode()) > MAX_DOCUMENT_BYTES:
        raise ValidationFailed("The manifest is too large.", code="manifest_invalid")
    try:
        doc = json.loads(text)
    except ValueError:
        raise ValidationFailed("The manifest is not JSON.", code="manifest_invalid") from None
    if not isinstance(doc, dict):
        raise ValidationFailed("The manifest is not a JSON object.", code="manifest_invalid")
    return doc


def _asset(value: Any) -> ReferencedAsset:
    if not isinstance(value, dict):
        raise ValidationFailed("An asset in the manifest is not valid.", code="manifest_invalid")
    key, url, ctype = value.get("key"), value.get("url"), value.get("contentType")
    ext = value.get("fileExtension")
    if not (isinstance(key, str) and _ASSET_KEY.match(key)):
        raise ValidationFailed("An asset key is not valid.", code="manifest_invalid")
    if not (isinstance(ctype, str) and ASSET_CONTENT_TYPES.match(ctype)):
        raise ValidationFailed("An asset content type is not valid.", code="manifest_invalid")
    if ext is not None and not (isinstance(ext, str) and _EXTENSION.match(ext)):
        raise ValidationFailed("An asset file extension is not valid.", code="manifest_invalid")
    hex_hash = hex_from_b64url(value.get("hash", ""))
    if not (isinstance(url, str) and url.startswith(("https://", "http://"))):
        raise ValidationFailed("An asset URL is not valid.", code="manifest_invalid")
    if not url.endswith(f"/app-updates/assets/{hex_hash}"):
        raise ValidationFailed(
            "Asset URLs must point at this server's app-update assets.", code="manifest_invalid"
        )
    return ReferencedAsset(hex_hash=hex_hash, url=url)


@dataclass(frozen=True, slots=True)
class CheckedManifest:
    id: UUID
    created_at: datetime
    assets: tuple[ReferencedAsset, ...]


def check_manifest(text: str, *, runtime: str) -> CheckedManifest:
    """The fields a phone relies on, checked before the manifest is stored."""
    doc = _document(text)
    try:
        update_id = UUID(str(doc.get("id")))
        created = datetime.fromisoformat(str(doc.get("createdAt")).replace("Z", "+00:00"))
    except ValueError:
        raise ValidationFailed(
            "The manifest id or createdAt is not valid.", code="manifest_invalid"
        ) from None
    if created.tzinfo is None:
        raise ValidationFailed("createdAt needs a time zone.", code="manifest_invalid")
    if doc.get("runtimeVersion") != runtime:
        raise ValidationFailed(
            "The manifest is for another runtime version.", code="manifest_runtime_mismatch"
        )
    assets = doc.get("assets")
    if not isinstance(assets, list) or len(assets) > MAX_ASSETS:
        raise ValidationFailed("The manifest's assets are not valid.", code="manifest_invalid")
    launch = _asset(doc.get("launchAsset"))
    return CheckedManifest(
        id=update_id,
        created_at=created,
        assets=(launch, *(_asset(a) for a in assets)),
    )


def check_rollback(text: str) -> datetime:
    doc = _document(text)
    if doc.get("type") != "rollBackToEmbedded":
        raise ValidationFailed(
            "A rollback is a rollBackToEmbedded directive.", code="manifest_invalid"
        )
    params = doc.get("parameters")
    try:
        at = datetime.fromisoformat(str((params or {}).get("commitTime")).replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        raise ValidationFailed(
            "The rollback needs parameters.commitTime.", code="manifest_invalid"
        ) from None
    if at.tzinfo is None:
        raise ValidationFailed("commitTime needs a time zone.", code="manifest_invalid")
    return at


@dataclass(frozen=True, slots=True)
class AppUpdate:
    """One published update or rollback. ``body`` is served byte for byte as signed."""

    id: UUID
    runtime_version: str
    platform: UpdatePlatform
    kind: UpdateKind
    body: str
    signature: str
    message: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class UpdateAsset:
    hex_hash: str
    content_type: str
    size: int
