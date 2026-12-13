"""Checks app update signatures against the mobile app's code signing certificate.

The certificate is public: it ships inside every app build. The private key stays in the mobile
repository's CI secrets, so this server can check signatures but never make one.
"""

from __future__ import annotations

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa


class CertificateSignatureVerifier:
    """RSA-SHA256 (PKCS#1 v1.5), the ``rsa-v1_5-sha256`` algorithm of Expo Updates."""

    def __init__(self, certificate_pem: str | None) -> None:
        self._key: rsa.RSAPublicKey | None = None
        if certificate_pem and certificate_pem.strip():
            cert = x509.load_pem_x509_certificate(certificate_pem.strip().encode())
            key = cert.public_key()
            if not isinstance(key, rsa.RSAPublicKey):
                raise ValueError("The app update certificate must hold an RSA key.")
            if key.key_size < 2048:
                raise ValueError("The app update certificate's key must be 2048 bits or more.")
            self._key = key

    @property
    def configured(self) -> bool:
        return self._key is not None

    def verify(self, body: str, signature: bytes) -> bool:
        if self._key is None or not signature:
            return False
        try:
            self._key.verify(signature, body.encode("utf-8"), padding.PKCS1v15(), hashes.SHA256())
        except InvalidSignature:
            return False
        return True
