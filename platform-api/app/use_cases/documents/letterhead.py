"""The school's letterhead: address, contacts, motto and crest printed on every document."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime

from app.domain.documents.document import Letterhead, detect_crest_type
from app.domain.identity.roles import Realm
from app.domain.shared.errors import NotFound
from app.use_cases.shared import audit
from app.use_cases.shared.ports import Clock, ObjectStore, Scope, UnitOfWorkFactory
from app.use_cases.shared.principal import Principal

VIEW = "organization:view"
UPDATE = "organization:update"


@dataclass(frozen=True, slots=True)
class LetterheadView:
    school_name: str
    address: str | None
    phone: str | None
    email: str | None
    website: str | None
    motto: str | None
    has_crest: bool
    updated_at: datetime | None

    @classmethod
    def of(cls, school_name: str, lh: Letterhead) -> LetterheadView:
        return cls(
            school_name=school_name,
            address=lh.address,
            phone=lh.phone,
            email=lh.email,
            website=lh.website,
            motto=lh.motto,
            has_crest=lh.crest_key is not None,
            updated_at=lh.updated_at,
        )


@dataclass(frozen=True, slots=True)
class CrestFile:
    content: bytes
    content_type: str


@dataclass(frozen=True, slots=True)
class UpdateLetterhead:
    address: str | None
    phone: str | None
    email: str | None
    website: str | None
    motto: str | None


class Letterheads:
    def __init__(self, *, uow_factory: UnitOfWorkFactory, clock: Clock, store: ObjectStore) -> None:
        self._uow_factory = uow_factory
        self._clock = clock
        self._store = store

    async def get(self, actor: Principal) -> LetterheadView:
        actor.require_realm(Realm.SCHOOL)
        actor.require(VIEW)
        tenant_id = actor.school_tenant_id
        async with self._uow_factory(Scope.tenant(tenant_id), read_only=True) as uow:
            tenant = await uow.tenants.get(tenant_id)
            lh = await uow.documents.letterhead() or Letterhead(tenant_id=tenant_id)
        return LetterheadView.of(tenant.name if tenant else "", lh)

    async def update(self, actor: Principal, cmd: UpdateLetterhead) -> LetterheadView:
        actor.require_realm(Realm.SCHOOL)
        actor.require(UPDATE)
        tenant_id = actor.school_tenant_id
        async with self._uow_factory(Scope.tenant(tenant_id)) as uow:
            tenant = await uow.tenants.get(tenant_id)
            lh = await uow.documents.letterhead() or Letterhead(tenant_id=tenant_id)
            lh.update(
                address=cmd.address,
                phone=cmd.phone,
                email=cmd.email,
                website=cmd.website,
                motto=cmd.motto,
                by=actor.user_id,
                now=self._clock.now(),
            )
            await uow.documents.save_letterhead(lh)
            uow.audit(
                audit.by(
                    actor, "documents.letterhead_updated", target_type="tenant", target_id=tenant_id
                )
            )
            await uow.commit()
        return LetterheadView.of(tenant.name if tenant else "", lh)

    async def set_crest(self, actor: Principal, data: bytes) -> LetterheadView:
        actor.require_realm(Realm.SCHOOL)
        actor.require(UPDATE)
        crest_type = detect_crest_type(data)
        digest = hashlib.sha256(data).hexdigest()
        tenant_id = actor.school_tenant_id
        async with self._uow_factory(Scope.tenant(tenant_id)) as uow:
            tenant = await uow.tenants.get(tenant_id)
            lh = await uow.documents.letterhead() or Letterhead(tenant_id=tenant_id)
            old = lh.crest_key
            key = lh.set_crest(
                crest_type=crest_type, sha256=digest, by=actor.user_id, now=self._clock.now()
            )
            # Stored first: a crest row never points at a missing file.
            await self._store.put(key, data, content_type=crest_type.value)
            await uow.documents.save_letterhead(lh)
            uow.audit(
                audit.by(
                    actor,
                    "documents.crest_changed",
                    target_type="tenant",
                    target_id=tenant_id,
                    sha256=digest,
                )
            )
            await uow.commit()
        if old and old != key:
            await self._store.delete(old)
        return LetterheadView.of(tenant.name if tenant else "", lh)

    async def remove_crest(self, actor: Principal) -> LetterheadView:
        actor.require_realm(Realm.SCHOOL)
        actor.require(UPDATE)
        tenant_id = actor.school_tenant_id
        async with self._uow_factory(Scope.tenant(tenant_id)) as uow:
            tenant = await uow.tenants.get(tenant_id)
            lh = await uow.documents.letterhead() or Letterhead(tenant_id=tenant_id)
            old = lh.remove_crest(by=actor.user_id, now=self._clock.now())
            await uow.documents.save_letterhead(lh)
            uow.audit(
                audit.by(
                    actor, "documents.crest_removed", target_type="tenant", target_id=tenant_id
                )
            )
            await uow.commit()
        if old:
            await self._store.delete(old)
        return LetterheadView.of(tenant.name if tenant else "", lh)

    async def crest(self, actor: Principal) -> CrestFile:
        actor.require_realm(Realm.SCHOOL)
        tenant_id = actor.school_tenant_id
        async with self._uow_factory(Scope.tenant(tenant_id), read_only=True) as uow:
            lh = await uow.documents.letterhead()
        if lh is None or lh.crest_key is None or lh.crest_type is None:
            raise NotFound("No crest uploaded.")
        return CrestFile(content=await self._store.get(lh.crest_key), content_type=lh.crest_type)


__all__ = ["CrestFile", "LetterheadView", "Letterheads", "UpdateLetterhead"]
