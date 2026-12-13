"""A throwaway code signing key and certificate, like the mobile app's, for app update tests."""

from __future__ import annotations

import base64
import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import cache
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import NameOID


@dataclass(frozen=True, slots=True)
class SigningKey:
    key: rsa.RSAPrivateKey
    certificate_pem: str

    def sign(self, body: str) -> str:
        """The ``expo-signature`` header value for this body."""
        sig = self.key.sign(body.encode("utf-8"), padding.PKCS1v15(), hashes.SHA256())
        return f'sig="{base64.b64encode(sig).decode()}", keyid="main"'


@cache
def signing_key(name: str = "main") -> SigningKey:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"Test app {name}")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=3650))
        .sign(key, hashes.SHA256())
    )
    return SigningKey(
        key=key, certificate_pem=cert.public_bytes(serialization.Encoding.PEM).decode()
    )


def b64url_sha256(data: bytes) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")


def asset_entry(
    base: str, data: bytes, *, ext: str, ctype: str, launch: bool = False
) -> dict[str, Any]:
    hex_hash = hashlib.sha256(data).hexdigest()
    entry: dict[str, Any] = {
        "hash": b64url_sha256(data),
        "key": hashlib.md5(data, usedforsecurity=False).hexdigest(),
        "contentType": ctype,
        "url": f"{base}/api/v1/app-updates/assets/{hex_hash}",
    }
    entry["fileExtension"] = ".bundle" if launch else ext
    return entry


def manifest(
    base: str,
    runtime: str,
    bundle: bytes,
    images: tuple[bytes, ...] = (),
    *,
    update_id: uuid.UUID | None = None,
    created_at: datetime | None = None,
) -> str:
    return json.dumps(
        {
            "id": str(update_id or uuid.uuid4()),
            "createdAt": (created_at or datetime.now(UTC)).isoformat().replace("+00:00", "Z"),
            "runtimeVersion": runtime,
            "launchAsset": asset_entry(
                base, bundle, ext=".bundle", ctype="application/javascript", launch=True
            ),
            "assets": [asset_entry(base, i, ext=".png", ctype="image/png") for i in images],
            "metadata": {},
            "extra": {"expoClient": {"name": "MA-SMS", "slug": "ma-sms", "version": runtime}},
        }
    )


def rollback(at: datetime | None = None) -> str:
    commit = (at or datetime.now(UTC)).isoformat().replace("+00:00", "Z")
    return json.dumps({"type": "rollBackToEmbedded", "parameters": {"commitTime": commit}})
