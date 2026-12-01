from __future__ import annotations

import pytest

from app.infrastructure.security.passwords import Argon2PasswordHasher, verify_legacy_scrypt

# From the old Node service: scryptSync("Secret#123", <hex salt string>, 32, N=2^14, r=8, p=1).
LEGACY = (
    "scrypt$14$8$1$d353b09b1460914a80b79b75852367ed$Ry7x+BUiJPede2q3VUocpi69yY45soos8VVGIMSg7yY="
)


def test_legacy_scrypt_hash_verifies() -> None:
    assert verify_legacy_scrypt(LEGACY, "Secret#123")
    assert not verify_legacy_scrypt(LEGACY, "secret#123")


@pytest.mark.parametrize(
    "bad",
    [
        "scrypt$14$8$1$salt",
        "scrypt$x$8$1$salt$AAAA",
        "scrypt$30$8$1$salt$" + "A" * 44,
        "scrypt$14$8$1$salt$!!notbase64!!",
        "scrypt$14$8$1$salt$AAAA",
        "bcrypt$14$8$1$salt$AAAA",
    ],
)
def test_malformed_legacy_hashes_fail_closed(bad: str) -> None:
    assert not verify_legacy_scrypt(bad, "Secret#123")


async def test_hasher_accepts_legacy_and_asks_for_rehash() -> None:
    hasher = Argon2PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)
    assert await hasher.verify(LEGACY, "Secret#123")
    assert not await hasher.verify(LEGACY, "wrong")
    assert hasher.needs_rehash(LEGACY)
    fresh = await hasher.hash("Secret#123")
    assert not hasher.needs_rehash(fresh)
