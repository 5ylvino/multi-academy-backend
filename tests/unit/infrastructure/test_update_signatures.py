"""The app update signature check, and reading the certificate and token from settings."""

from __future__ import annotations

import base64
from datetime import UTC, datetime, timedelta

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from app.infrastructure.config.settings import Settings, normalize_certificate_pem
from app.infrastructure.security.update_signatures import CertificateSignatureVerifier
from tests.fakes.update_signing import signing_key


def _raw(header: str) -> bytes:
    return base64.b64decode(header.split('"')[1])


def test_signatures_from_the_apps_key_verify() -> None:
    key = signing_key()
    verifier = CertificateSignatureVerifier(key.certificate_pem)
    assert verifier.configured
    body = '{"id":"x"}'
    assert verifier.verify(body, _raw(key.sign(body)))
    assert not verifier.verify(body + " ", _raw(key.sign(body)))
    assert not verifier.verify(body, b"")
    other = signing_key("other")
    assert not verifier.verify(body, _raw(other.sign(body)))


def test_without_a_certificate_nothing_verifies() -> None:
    verifier = CertificateSignatureVerifier(None)
    assert not verifier.configured
    assert not verifier.verify("{}", b"sig")
    assert not CertificateSignatureVerifier("  ").configured


def test_only_rsa_certificates_of_2048_bits_or_more() -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "ec")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now)
        .not_valid_after(now + timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    with pytest.raises(ValueError, match="RSA"):
        CertificateSignatureVerifier(cert.public_bytes(serialization.Encoding.PEM).decode())


def test_certificate_setting_accepts_pasted_forms() -> None:
    pem = signing_key().certificate_pem
    assert normalize_certificate_pem(pem) == pem
    assert normalize_certificate_pem(pem.strip().replace("\n", "\\n")) == pem
    assert normalize_certificate_pem(base64.b64encode(pem.encode()).decode()) == pem
    assert normalize_certificate_pem("  ") is None
    with pytest.raises(ValueError, match="base64"):
        normalize_certificate_pem("not a cert")
    with pytest.raises(ValueError, match="PEM certificate"):
        normalize_certificate_pem("-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----")


def test_publish_token_must_be_long() -> None:
    assert Settings(app_updates_publish_token="  ").app_updates_publish_token is None  # type: ignore[arg-type]
    token = "t" * 40
    s = Settings(app_updates_publish_token=token)  # type: ignore[arg-type]
    assert s.app_updates_publish_token is not None
    assert s.app_updates_publish_token.get_secret_value() == token
    with pytest.raises(ValueError, match="32"):
        Settings(app_updates_publish_token="short")  # type: ignore[arg-type]
