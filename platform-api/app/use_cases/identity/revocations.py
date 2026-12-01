"""Refuse access tokens of sessions that were revoked before the token ran out.

Access tokens are short-lived (15 minutes by default) and checked without a database read. When
a session is revoked (sign out, sign out other devices, a password change or reset, an MFA
reset, a stolen refresh token) its family goes on a deny list in the cache for as long as an
access token from it could still be valid, and every request checks that list.
"""

from __future__ import annotations

from collections.abc import Iterable
from uuid import UUID

from app.use_cases.shared.ports import Cache

_GRACE_SECONDS = 60  # clock skew between servers


def _key(family_id: UUID) -> str:
    return f"revoked:family:{family_id}"


class SessionRevocations:
    def __init__(self, *, cache: Cache, access_ttl_seconds: int) -> None:
        self._cache = cache
        self._ttl = access_ttl_seconds + _GRACE_SECONDS

    async def revoke(self, families: Iterable[UUID]) -> None:
        for family in set(families):
            await self._cache.set_json(_key(family), 1, self._ttl)

    async def is_revoked(self, family_id: UUID) -> bool:
        return await self._cache.get_json(_key(family_id)) is not None
