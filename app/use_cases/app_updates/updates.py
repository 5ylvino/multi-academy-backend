"""Serving and publishing over-the-air updates for the mobile app (Expo Updates protocol v1).

Phones ask for the newest update for their runtime version and platform on every launch, before
anyone signs in, so reading is public and cached briefly. Publishing needs the publish token and
is done by the mobile repository's CI on every merge to ``main``. The manifest is signed there;
this server checks the signature against the app's certificate before storing it, and serves it
byte for byte, so nothing it stores can be changed without phones refusing it.
"""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass
from uuid import UUID

from app.domain.app_updates.updates import (
    ASSET_CONTENT_TYPES,
    MAX_ASSET_BYTES,
    AppUpdate,
    UpdateAsset,
    UpdateKind,
    asset_hash,
    check_manifest,
    check_rollback,
    platform_of,
    runtime_version,
    signature_bytes,
)
from app.domain.shared.errors import (
    AuthenticationFailed,
    Conflict,
    FeatureDisabled,
    NotFound,
    ValidationFailed,
)
from app.domain.shared.ids import new_id
from app.use_cases.shared import audit
from app.use_cases.shared.ports import (
    Cache,
    Clock,
    ObjectStore,
    RateLimiter,
    Scope,
    UnitOfWorkFactory,
    UpdateSignatureVerifier,
)

CACHE_SECONDS = 15
_NONE = {"none": True}


def object_key(hex_hash: str) -> str:
    return f"app-updates/{hex_hash}"


@dataclass(frozen=True, slots=True)
class ServedUpdate:
    update_id: UUID
    kind: UpdateKind
    body: str
    signature: str


@dataclass(frozen=True, slots=True)
class PublishCommand:
    platform: str
    runtime_version: str
    kind: str
    body: str
    signature: str
    message: str


@dataclass(frozen=True, slots=True)
class PublishedUpdate:
    id: UUID
    kind: str
    platform: str
    runtime_version: str
    message: str
    created_at: str


class AppUpdates:
    def __init__(
        self,
        *,
        uow_factory: UnitOfWorkFactory,
        clock: Clock,
        store: ObjectStore,
        cache: Cache,
        limiter: RateLimiter,
        verifier: UpdateSignatureVerifier,
        publish_token: str | None,
    ) -> None:
        self._uow_factory = uow_factory
        self._clock = clock
        self._store = store
        self._cache = cache
        self._limiter = limiter
        self._verifier = verifier
        self._token = publish_token

    # ---- phones -------------------------------------------------------------------------------

    async def latest(self, runtime: str, platform: str) -> ServedUpdate | None:
        rt, pf = runtime_version(runtime), platform_of(platform)
        key = f"app-update:{pf.value}:{rt}"
        cached = await self._cache.get_json(key)
        if isinstance(cached, dict):
            if cached.get("none"):
                return None
            return ServedUpdate(
                update_id=UUID(cached["id"]),
                kind=UpdateKind(cached["kind"]),
                body=cached["body"],
                signature=cached["signature"],
            )
        async with self._uow_factory(Scope.registry(), read_only=True) as uow:
            found = await uow.app_updates.latest(rt, pf)
        if found is None:
            await self._cache.set_json(key, _NONE, CACHE_SECONDS)
            return None
        served = ServedUpdate(
            update_id=found.id, kind=found.kind, body=found.body, signature=found.signature
        )
        await self._cache.set_json(
            key,
            {
                "id": str(served.update_id),
                "kind": served.kind.value,
                "body": served.body,
                "signature": served.signature,
            },
            CACHE_SECONDS,
        )
        return served

    async def asset(self, hex_hash: str) -> tuple[UpdateAsset, bytes]:
        h = asset_hash(hex_hash)
        async with self._uow_factory(Scope.registry(), read_only=True) as uow:
            found = await uow.app_updates.asset(h)
        if found is None:
            raise NotFound("No such asset.")
        return found, await self._store.get(object_key(h))

    # ---- publishing (CI) ----------------------------------------------------------------------

    async def authorize(self, token: str | None, *, client_ip: str | None) -> None:
        """Publishing is off until both the token and the app's certificate are set."""
        if not self._token or not self._verifier.configured:
            raise FeatureDisabled(
                "Publishing app updates is not set up on this server.", code="updates_not_set_up"
            )
        await self._limiter.hit(
            f"app-updates:publish:{client_ip or 'unknown'}", limit=600, window_seconds=600
        )
        if not token or not hmac.compare_digest(token.encode(), self._token.encode()):
            raise AuthenticationFailed("The publish token is not valid.", code="invalid_token")

    async def missing(self, hex_hashes: list[str]) -> list[str]:
        hashes = [asset_hash(h) for h in hex_hashes]
        async with self._uow_factory(Scope.registry(), read_only=True) as uow:
            return await uow.app_updates.missing_assets(hashes)

    async def upload_asset(self, hex_hash: str, *, content_type: str, data: bytes) -> None:
        h = asset_hash(hex_hash)
        ctype = (content_type or "").split(";")[0].strip().lower()
        if not ASSET_CONTENT_TYPES.match(ctype):
            raise ValidationFailed("Give the asset's content type.", code="asset_type_invalid")
        if len(data) > MAX_ASSET_BYTES:
            raise ValidationFailed("The asset is too large.", code="asset_too_large")
        if hashlib.sha256(data).hexdigest() != h:
            raise ValidationFailed("The asset doesn't match its hash.", code="asset_hash_mismatch")
        # Bytes first: a row never names a file that isn't stored.
        await self._store.put(object_key(h), data, content_type=ctype)
        # audit: not needed. Content-addressed bytes; the update that uses them is audited.
        async with self._uow_factory(Scope.registry()) as uow:
            await uow.app_updates.add_asset(
                UpdateAsset(hex_hash=h, content_type=ctype, size=len(data))
            )
            await uow.commit()

    async def publish(self, cmd: PublishCommand) -> PublishedUpdate:
        pf, rt = platform_of(cmd.platform), runtime_version(cmd.runtime_version)
        try:
            kind = UpdateKind(cmd.kind)
        except ValueError:
            raise ValidationFailed(
                "kind must be update or rollback.", details={"field": "kind"}
            ) from None
        message = " ".join((cmd.message or "").split())[:300]
        if not self._verifier.verify(cmd.body, signature_bytes(cmd.signature)):
            raise ValidationFailed(
                "The signature doesn't match the app's certificate.", code="signature_invalid"
            )
        update_id = new_id()
        hashes: list[str] = []
        if kind is UpdateKind.UPDATE:
            checked = check_manifest(cmd.body, runtime=rt)
            update_id = checked.id
            hashes = [a.hex_hash for a in checked.assets]
        else:
            check_rollback(cmd.body)
        now = self._clock.now()
        async with self._uow_factory(Scope.registry()) as uow:
            missing = await uow.app_updates.missing_assets(hashes)
            if missing:
                raise ValidationFailed(
                    "Upload the update's files first.",
                    code="assets_missing",
                    details={"missing": missing[:50]},
                )
            if kind is UpdateKind.UPDATE and await uow.app_updates.exists(update_id):
                raise Conflict("This update was already published.", code="duplicate_update")
            update = AppUpdate(
                id=update_id,
                runtime_version=rt,
                platform=pf,
                kind=kind,
                body=cmd.body,
                signature=cmd.signature,
                message=message,
                created_at=now,
            )
            await uow.app_updates.add(update)
            uow.audit(
                audit.system(
                    f"app_updates.{kind.value}_published",
                    target_type="app_update",
                    target_id=update_id,
                    tenant_id=None,
                    platform=pf.value,
                    runtime_version=rt,
                    message=message,
                )
            )
            await uow.commit()
        await self._cache.delete(f"app-update:{pf.value}:{rt}")
        return PublishedUpdate(
            id=update_id,
            kind=kind.value,
            platform=pf.value,
            runtime_version=rt,
            message=message,
            created_at=now.isoformat(),
        )

    async def history(self, platform: str | None, *, limit: int) -> list[PublishedUpdate]:
        pf = platform_of(platform) if platform else None
        async with self._uow_factory(Scope.registry(), read_only=True) as uow:
            rows = await uow.app_updates.history(pf, limit=max(1, min(limit, 100)))
        return [
            PublishedUpdate(
                id=r.id,
                kind=r.kind.value,
                platform=r.platform.value,
                runtime_version=r.runtime_version,
                message=r.message,
                created_at=r.created_at.isoformat(),
            )
            for r in rows
        ]
