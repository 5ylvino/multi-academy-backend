"""Phones registered for push notifications, their Expo tickets, and the announcement sweep."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import and_, delete, exists, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.communication.push import PushDevice
from app.domain.communication.repositories import PushTarget, PushTicket
from app.infrastructure.persistence.models.communication import (
    AnnouncementRow,
    PushDeviceRow,
    PushTicketRow,
)
from app.infrastructure.persistence.models.identity import AuthSessionRow, SchoolUserRow
from app.infrastructure.persistence.repositories.scope_state import ScopeState


class SqlPushRepository:
    def __init__(self, session: AsyncSession, scope: ScopeState) -> None:
        self._s = session
        self._scope = scope

    @property
    def _tid(self) -> UUID:
        if self._scope.tenant_id is None:
            raise RuntimeError("Push devices need a tenant scope.")
        return self._scope.tenant_id

    def _platform(self) -> None:
        if not self._scope.platform:
            raise RuntimeError("This push sweep runs platform-wide.")

    async def save_device(self, device: PushDevice) -> UUID:
        d = PushDeviceRow
        stmt = pg_insert(d).values(
            tenant_id=self._tid,
            id=device.id,
            user_id=device.user_id,
            session_family=device.session_family,
            token=device.token,
            platform=device.platform.value,
            app_version=device.app_version,
            locale=device.locale,
            created_at=device.created_at,
            last_seen_at=device.last_seen_at,
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=[d.tenant_id, d.token],
            set_={
                "user_id": stmt.excluded.user_id,
                "session_family": stmt.excluded.session_family,
                "platform": stmt.excluded.platform,
                "app_version": stmt.excluded.app_version,
                "locale": stmt.excluded.locale,
                "last_seen_at": stmt.excluded.last_seen_at,
            },
        )
        stored: UUID = (await self._s.execute(stmt.returning(d.id))).scalar_one()
        return stored

    async def remove_device(self, device_id: UUID, *, user_id: UUID) -> bool:
        d = PushDeviceRow
        result = await self._s.execute(
            delete(d)
            .where(d.tenant_id == self._tid, d.id == device_id, d.user_id == user_id)
            .returning(d.id)
        )
        return result.first() is not None

    async def targets(self, user_ids: list[UUID], *, now: datetime) -> list[PushTarget]:
        if not user_ids:
            return []
        d, u, a = PushDeviceRow, SchoolUserRow, AuthSessionRow
        live_sign_in = exists().where(
            a.family_id == d.session_family,
            a.user_id == d.user_id,
            a.tenant_id == d.tenant_id,
            a.revoked_at.is_(None),
            a.expires_at > now,
        )
        stmt = (
            select(d.id, d.user_id, d.token)
            .join(u, and_(u.tenant_id == d.tenant_id, u.id == d.user_id))
            .where(
                d.tenant_id == self._tid,
                d.user_id.in_(user_ids),
                u.status == "active",
                live_sign_in,
            )
            .order_by(d.user_id, d.id)
        )
        rows = await self._s.execute(stmt)
        return [PushTarget(device_id=i, user_id=uid, token=t) for i, uid, t in rows.all()]

    async def forget_tokens(self, tokens: list[str]) -> int:
        if not tokens:
            return 0
        d = PushDeviceRow
        result = await self._s.execute(
            delete(d).where(d.tenant_id == self._tid, d.token.in_(tokens)).returning(d.id)
        )
        return len(result.all())

    async def add_tickets(self, tickets: list[PushTicket], *, now: datetime) -> None:
        if not tickets:
            return
        await self._s.execute(
            pg_insert(PushTicketRow)
            .values(
                [
                    {
                        "id": t.id,
                        "tenant_id": t.tenant_id,
                        "device_id": t.device_id,
                        "created_at": now,
                    }
                    for t in tickets
                ]
            )
            .on_conflict_do_nothing(index_elements=[PushTicketRow.id])
        )

    async def tickets_to_check(self, *, sent_before: datetime, limit: int) -> list[PushTicket]:
        self._platform()
        t = PushTicketRow
        rows = await self._s.execute(
            select(t.id, t.tenant_id, t.device_id)
            .where(t.created_at < sent_before)
            .order_by(t.created_at)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        return [PushTicket(id=i, tenant_id=tid, device_id=did) for i, tid, did in rows.all()]

    async def remove_tickets(self, ids: list[str]) -> None:
        if ids:
            await self._s.execute(delete(PushTicketRow).where(PushTicketRow.id.in_(ids)))

    async def remove_devices(self, device_ids: list[UUID]) -> int:
        self._platform()
        if not device_ids:
            return 0
        d = PushDeviceRow
        result = await self._s.execute(delete(d).where(d.id.in_(device_ids)).returning(d.id))
        return len(result.all())

    async def purge(self, *, tickets_before: datetime, devices_unseen_since: datetime) -> int:
        self._platform()
        tickets = await self._s.execute(
            delete(PushTicketRow)
            .where(PushTicketRow.created_at < tickets_before)
            .returning(PushTicketRow.id)
        )
        devices = await self._s.execute(
            delete(PushDeviceRow)
            .where(PushDeviceRow.last_seen_at < devices_unseen_since)
            .returning(PushDeviceRow.id)
        )
        return len(tickets.all()) + len(devices.all())

    async def claim_due_announcements(
        self, *, now: datetime, oldest: datetime, limit: int
    ) -> list[tuple[UUID, UUID]]:
        self._platform()
        a = AnnouncementRow
        rows = (
            await self._s.execute(
                select(a.tenant_id, a.id, a.publish_at, a.expires_at)
                .where(a.pushed_at.is_(None), a.withdrawn_at.is_(None), a.publish_at <= now)
                .order_by(a.publish_at)
                .limit(limit)
                .with_for_update(skip_locked=True)
            )
        ).all()
        if not rows:
            return []
        await self._s.execute(
            update(a)
            .where(tuple_(a.tenant_id, a.id).in_([(r.tenant_id, r.id) for r in rows]))
            .values(pushed_at=now)
        )
        return [
            (r.tenant_id, r.id)
            for r in rows
            if r.publish_at >= oldest and (r.expires_at is None or r.expires_at > now)
        ]
