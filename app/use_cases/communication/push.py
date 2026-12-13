"""Push notifications to the mobile app: phone registration, sending, and the worker's sweeps.

Sending is at least once, like the outbox that drives it: if the worker stops part way, a retry
may buzz some phones twice. A phone whose sign-in has ended gets nothing, and Expo's delivery
receipts tell the worker which phones no longer exist, so those registrations are dropped.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID

import structlog

from app.domain.communication.push import (
    MAX_PUSH_AGE_HOURS,
    AnnouncementLive,
    PushContent,
    PushDevice,
    announcement_push,
    for_lock_screen,
)
from app.domain.communication.repositories import PushTarget, PushTicket
from app.domain.identity.roles import Realm
from app.domain.shared.errors import NotFound
from app.use_cases.shared.ports import (
    Clock,
    PushMessage,
    PushResult,
    PushSender,
    Scope,
    UnitOfWorkFactory,
)
from app.use_cases.shared.principal import Principal

_log = structlog.get_logger(__name__)

#: Expo keeps receipts for about a day and has most within 15 minutes.
RECEIPT_DELAY = timedelta(minutes=15)
RECEIPT_WINDOW = timedelta(hours=24)
#: A phone that hasn't opened the app in this long is assumed gone.
DEVICE_IDLE = timedelta(days=120)
RECEIPT_BATCH = 1000
ANNOUNCEMENT_BATCH = 50


@dataclass(frozen=True, slots=True)
class RegisteredDevice:
    id: UUID


class PushDevices:
    """The signed-in person's phones (``/me/push-devices``)."""

    def __init__(self, *, uow_factory: UnitOfWorkFactory, clock: Clock) -> None:
        self._uow_factory = uow_factory
        self._clock = clock

    async def register(
        self,
        principal: Principal,
        *,
        token: str,
        platform: str,
        app_version: str | None,
        locale: str | None,
    ) -> RegisteredDevice:
        principal.require_realm(Realm.SCHOOL)
        assert principal.tenant_id is not None  # the school realm always has one
        device = PushDevice.register(
            tenant_id=principal.tenant_id,
            user_id=principal.user_id,
            session_family=principal.session_family,
            token=token,
            platform=platform,
            app_version=app_version,
            locale=locale,
            now=self._clock.now(),
        )
        # audit: not needed. A person's own phone setting, made under a sign-in the trail records.
        async with self._uow_factory(Scope.tenant(principal.tenant_id)) as uow:
            stored = await uow.push.save_device(device)
            await uow.commit()
        return RegisteredDevice(id=stored)

    async def unregister(self, principal: Principal, device_id: UUID) -> None:
        principal.require_realm(Realm.SCHOOL)
        assert principal.tenant_id is not None
        # audit: not needed. A person's own phone setting, removed at sign-out.
        async with self._uow_factory(Scope.tenant(principal.tenant_id)) as uow:
            removed = await uow.push.remove_device(device_id, user_id=principal.user_id)
            if not removed:
                raise NotFound("This phone is not registered.")
            await uow.commit()


async def _deliver(
    *,
    sender: PushSender,
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    tenant_id: UUID,
    batch: Sequence[tuple[PushTarget, PushContent, int | None]],
) -> None:
    """Send, then keep the receipts to check and drop phones Expo says are gone."""
    if not batch:
        return
    results = await sender.send(
        [PushMessage(to=t.token, content=c, badge=badge) for t, c, badge in batch]
    )
    tickets: list[PushTicket] = []
    gone: list[str] = []
    for (target, _, _), result in zip(batch, results, strict=True):
        if result.device_gone:
            gone.append(target.token)
        elif result.ticket_id:
            tickets.append(
                PushTicket(id=result.ticket_id, tenant_id=tenant_id, device_id=target.device_id)
            )
        elif result.error:
            _log.warning("push.refused", error=result.error)
    # audit: not needed. Delivery bookkeeping from Expo's answer, no one's decision.
    async with uow_factory(Scope.tenant(tenant_id)) as uow:
        await uow.push.forget_tokens(gone)
        await uow.push.add_tickets(tickets, now=clock.now())
        await uow.commit()


class SendNotificationPushes:
    """Handles ``communication.notified``: each new inbox notice goes to its person's phones."""

    def __init__(self, *, sender: PushSender, uow_factory: UnitOfWorkFactory, clock: Clock) -> None:
        self._sender = sender
        self._uow_factory = uow_factory
        self._clock = clock

    async def __call__(self, payload: Mapping[str, Any]) -> None:
        if not self._sender.enabled:
            return
        tenant_id = UUID(str(payload["tenant_id"]))
        ids = [UUID(str(i)) for i in payload.get("notification_ids") or []]
        now = self._clock.now()
        cutoff = now - timedelta(hours=MAX_PUSH_AGE_HOURS)
        async with self._uow_factory(Scope.tenant(tenant_id), read_only=True) as uow:
            tenant = await uow.tenants.get(tenant_id)
            if tenant is None:
                return
            notices = [
                n
                for n in await uow.communication.notifications_by_id(ids)
                if n.read_at is None and n.created_at >= cutoff
            ]
            people = sorted({n.user_id for n in notices})
            targets = await uow.push.targets(people, now=now)
            badges = await uow.communication.unread_counts(people)
        phones: dict[UUID, list[PushTarget]] = {}
        for target in targets:
            phones.setdefault(target.user_id, []).append(target)
        batch = [
            (target, for_lock_screen(n, tenant.name), badges.get(n.user_id, 0))
            for n in notices
            for target in phones.get(n.user_id, [])
        ]
        await _deliver(
            sender=self._sender,
            uow_factory=self._uow_factory,
            clock=self._clock,
            tenant_id=tenant_id,
            batch=batch,
        )


class SendAnnouncementPush:
    """Handles ``communication.announcement_live``: the title goes to the audience's phones."""

    def __init__(self, *, sender: PushSender, uow_factory: UnitOfWorkFactory, clock: Clock) -> None:
        self._sender = sender
        self._uow_factory = uow_factory
        self._clock = clock

    async def __call__(self, payload: Mapping[str, Any]) -> None:
        if not self._sender.enabled:
            return
        tenant_id = UUID(str(payload["tenant_id"]))
        announcement_id = UUID(str(payload["announcement_id"]))
        now = self._clock.now()
        async with self._uow_factory(Scope.tenant(tenant_id), read_only=True) as uow:
            tenant = await uow.tenants.get(tenant_id)
            announcement = await uow.communication.get_announcement(announcement_id)
            if (
                tenant is None
                or announcement is None
                or announcement.withdrawn_at is not None
                or (announcement.expires_at is not None and announcement.expires_at <= now)
            ):
                return
            term = await uow.academics.current_term()
            people = await uow.communication.audience_user_ids(
                announcement.audience, session_id=term.session_id if term else None
            )
            # The author already knows.
            targets = await uow.push.targets(
                [p for p in people if p != announcement.author_id], now=now
            )
        content = announcement_push(
            announcement_id=announcement.id,
            title=announcement.title,
            school=tenant.name,
            urgent=announcement.priority.value == "urgent",
        )
        await _deliver(
            sender=self._sender,
            uow_factory=self._uow_factory,
            clock=self._clock,
            tenant_id=tenant_id,
            batch=[(t, content, None) for t in targets],
        )


@dataclass(frozen=True, slots=True)
class ReceiptReport:
    checked: int
    dropped_devices: int
    purged: int


class PushMaintenance:
    """The worker's push sweeps. Each is safe to run on several replicas at once."""

    def __init__(self, *, sender: PushSender, uow_factory: UnitOfWorkFactory, clock: Clock) -> None:
        self._sender = sender
        self._uow_factory = uow_factory
        self._clock = clock

    async def queue_due_announcements(self) -> int:
        """Announcements that went live since the last sweep get one push each (by outbox)."""
        now = self._clock.now()
        # audit: not needed. Marks announcements as pushed; publishing them was audited.
        async with self._uow_factory(Scope.platform_wide()) as uow:
            due = await uow.push.claim_due_announcements(
                now=now, oldest=now - timedelta(hours=MAX_PUSH_AGE_HOURS), limit=ANNOUNCEMENT_BATCH
            )
            if self._sender.enabled:
                for tenant_id, announcement_id in due:
                    uow.publish(
                        AnnouncementLive(tenant_id=tenant_id, announcement_id=announcement_id)
                    )
            await uow.commit()
        return len(due) if self._sender.enabled else 0

    async def check_receipts(self) -> ReceiptReport:
        # audit: not needed. Drops phones Expo reports gone and old tickets: bookkeeping.
        now = self._clock.now()
        checked = dropped = 0
        if self._sender.enabled:
            async with self._uow_factory(Scope.platform_wide()) as uow:
                tickets = await uow.push.tickets_to_check(
                    sent_before=now - RECEIPT_DELAY, limit=RECEIPT_BATCH
                )
                receipts: dict[str, PushResult] = (
                    await self._sender.receipts([t.id for t in tickets]) if tickets else {}
                )
                gone = [t.device_id for t in tickets if (r := receipts.get(t.id)) and r.device_gone]
                dropped = await uow.push.remove_devices(sorted(set(gone)))
                await uow.push.remove_tickets([t.id for t in tickets if t.id in receipts])
                checked = len(receipts)
                await uow.commit()
        async with self._uow_factory(Scope.platform_wide()) as uow:
            purged = await uow.push.purge(
                tickets_before=now - RECEIPT_WINDOW, devices_unseen_since=now - DEVICE_IDLE
            )
            await uow.commit()
        return ReceiptReport(checked=checked, dropped_devices=dropped, purged=purged)
