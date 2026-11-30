"""Argon2id password hashing, run off the event loop because it is CPU-bound by design.

Hashes imported from the old system (``scrypt$<log2 N>$<r>$<p>$<salt>$<base64 key>``, written
by its Node service) are still accepted, and ``needs_rehash`` reports them so sign-in replaces
each with Argon2id the first time its owner signs in.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import hmac

from argon2 import PasswordHasher as _Argon2
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

_DUMMY_PASSWORD = "timing-equaliser-password"  # noqa: S105 - not a credential


class Argon2PasswordHasher:
    """OWASP-recommended Argon2id parameters (m=19 MiB, t=2, p=1) unless tuned otherwise."""

    def __init__(
        self, *, time_cost: int = 2, memory_cost: int = 19_456, parallelism: int = 1
    ) -> None:
        self._hasher = _Argon2(
            time_cost=time_cost, memory_cost=memory_cost, parallelism=parallelism
        )
        self._dummy_hash = self._hasher.hash(_DUMMY_PASSWORD)

    async def hash(self, password: str) -> str:
        return await asyncio.to_thread(self._hasher.hash, password)

    async def verify(self, password_hash: str, password: str) -> bool:
        return await asyncio.to_thread(self._verify_sync, password_hash, password)

    def needs_rehash(self, password_hash: str) -> bool:
        try:
            return self._hasher.check_needs_rehash(password_hash)
        except InvalidHashError:
            return True

    async def burn_time(self) -> None:
        await self.verify(self._dummy_hash, "not-the-password")

    def _verify_sync(self, password_hash: str, password: str) -> bool:
        if password_hash.startswith("scrypt$"):
            return verify_legacy_scrypt(password_hash, password)
        try:
            return self._hasher.verify(password_hash, password)
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            return False


_LEGACY_MAX_LOG2_N = 17
_LEGACY_MAX_KEY = 64


def verify_legacy_scrypt(encoded: str, password: str) -> bool:
    """Check a password against the old system's scrypt hash. The salt is used as the text it was
    stored as (Node passed the hex string itself, not its bytes)."""
    parts = encoded.split("$")
    if len(parts) != 6 or parts[0] != "scrypt":
        return False
    try:
        log2_n, r, p = int(parts[1]), int(parts[2]), int(parts[3])
        expected = base64.b64decode(parts[5], validate=True)
    except (ValueError, binascii.Error):
        return False
    if not (1 <= log2_n <= _LEGACY_MAX_LOG2_N and 1 <= r <= 32 and 1 <= p <= 16):
        return False
    if not 16 <= len(expected) <= _LEGACY_MAX_KEY:
        return False
    derived = hashlib.scrypt(
        password.encode(),
        salt=parts[4].encode(),
        n=1 << log2_n,
        r=r,
        p=p,
        maxmem=256 * 1024 * 1024,
        dklen=len(expected),
    )
    return hmac.compare_digest(derived, expected)
