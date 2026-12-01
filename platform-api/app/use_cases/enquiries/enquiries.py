"""Take demo and contact requests from the public website, and let the sales team work them.

The public form needs no account. It is rate limited per address and per email, and a hidden
honeypot field quietly drops bots: they get the same answer as a person, so they can't tell.
The owner console lists, opens and updates enquiries (``tickets:read`` / ``tickets:write``).
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from app.domain.enquiries.enquiry import Enquiry, EnquiryKind, EnquiryStatus, reference_for
from app.domain.enquiries.events import EnquiryReceived
from app.domain.identity.roles import Realm
from app.domain.shared.errors import NotFound, ValidationFailed
from app.domain.shared.ids import new_id
from app.domain.shared.value_objects import EmailAddress, Page
from app.use_cases.shared import audit
from app.use_cases.shared.pagination import clamp_limit
from app.use_cases.shared.ports import Clock, RateLimiter, Scope, UnitOfWorkFactory
from app.use_cases.shared.principal import Principal

#: Per address: a school may send a few, a script may not.
IP_LIMIT = (5, 3600)
#: Per email: enough for a correction or a follow-up the same day.
EMAIL_LIMIT = (3, 86400)


@dataclass(frozen=True, slots=True)
class EnquiryView:
    id: UUID
    reference: str
    kind: str
    name: str
    email: str
    phone: str
    organization: str
    message: str
    status: str
    note: str
    created_at: datetime
    updated_at: datetime
    updated_by: UUID | None

    @classmethod
    def of(cls, e: Enquiry) -> EnquiryView:
        return cls(
            id=e.id,
            reference=e.reference,
            kind=e.kind.value,
            name=e.name,
            email=e.email,
            phone=e.phone,
            organization=e.organization,
            message=e.message,
            status=e.status.value,
            note=e.note,
            created_at=e.created_at,
            updated_at=e.updated_at,
            updated_by=e.updated_by,
        )


def _parse[E: (EnquiryKind, EnquiryStatus)](
    enum: type[E], value: str | None, field: str
) -> E | None:
    if value is None or value == "":
        return None
    try:
        return enum(value)
    except ValueError as exc:
        raise ValidationFailed(f"Unknown {field}.", details={"field": field}) from exc


@dataclass(frozen=True, slots=True)
class SubmitEnquiryCommand:
    kind: str
    name: str
    email: str
    phone: str
    organization: str
    message: str
    #: Hidden from people by the form. Anything in it means a bot filled the form in.
    honeypot: str
    client_ip: str | None


@dataclass(frozen=True, slots=True)
class SubmittedEnquiry:
    reference: str


class SubmitEnquiry:
    def __init__(
        self, *, uow_factory: UnitOfWorkFactory, clock: Clock, limiter: RateLimiter
    ) -> None:
        self._uow_factory = uow_factory
        self._clock = clock
        self._limiter = limiter

    async def __call__(self, cmd: SubmitEnquiryCommand) -> SubmittedEnquiry:
        await self._limiter.hit(
            f"enquiry:ip:{cmd.client_ip}", limit=IP_LIMIT[0], window_seconds=IP_LIMIT[1]
        )
        kind = _parse(EnquiryKind, cmd.kind, "kind") or EnquiryKind.DEMO
        email = EmailAddress(cmd.email).value
        if cmd.honeypot.strip():
            return SubmittedEnquiry(reference=reference_for(secrets.randbelow(900_000) + 100_000))
        await self._limiter.hit(
            f"enquiry:email:{email}", limit=EMAIL_LIMIT[0], window_seconds=EMAIL_LIMIT[1]
        )
        now = self._clock.now()
        async with self._uow_factory(Scope.registry()) as uow:
            enquiry = Enquiry.submit(
                id=new_id(),
                number=await uow.enquiries.next_number(),
                kind=kind,
                name=cmd.name,
                email=email,
                phone=cmd.phone,
                organization=cmd.organization,
                message=cmd.message,
                now=now,
            )
            await uow.enquiries.add(enquiry)
            uow.publish(EnquiryReceived(enquiry_id=enquiry.id))
            uow.audit(
                audit.system(
                    "enquiry.received",
                    target_type="enquiry",
                    target_id=enquiry.id,
                    tenant_id=None,
                    reference=enquiry.reference,
                    kind=enquiry.kind.value,
                )
            )
            await uow.commit()
        return SubmittedEnquiry(reference=enquiry.reference)


class ListEnquiries:
    def __init__(self, *, uow_factory: UnitOfWorkFactory) -> None:
        self._uow_factory = uow_factory

    async def __call__(
        self,
        actor: Principal,
        *,
        status: str | None,
        kind: str | None,
        search: str | None,
        cursor: str | None,
        limit: int | None,
    ) -> Page[EnquiryView]:
        actor.require_realm(Realm.PLATFORM)
        actor.require("tickets:read")
        status_filter = _parse(EnquiryStatus, status, "status")
        kind_filter = _parse(EnquiryKind, kind, "kind")
        async with self._uow_factory(Scope.platform_wide(), read_only=True) as uow:
            page = await uow.enquiries.list(
                status=status_filter,
                kind=kind_filter,
                search=(search or "").strip() or None,
                cursor=cursor,
                limit=clamp_limit(limit),
            )
        return Page(items=[EnquiryView.of(e) for e in page.items], next_cursor=page.next_cursor)


class EnquiryCounts:
    def __init__(self, *, uow_factory: UnitOfWorkFactory) -> None:
        self._uow_factory = uow_factory

    async def __call__(self, actor: Principal) -> dict[str, int]:
        actor.require_realm(Realm.PLATFORM)
        actor.require("tickets:read")
        async with self._uow_factory(Scope.platform_wide(), read_only=True) as uow:
            counts = await uow.enquiries.count_by_status()
        return {s.value: counts.get(s.value, 0) for s in EnquiryStatus}


class GetEnquiry:
    def __init__(self, *, uow_factory: UnitOfWorkFactory) -> None:
        self._uow_factory = uow_factory

    async def __call__(self, actor: Principal, enquiry_id: UUID) -> EnquiryView:
        actor.require_realm(Realm.PLATFORM)
        actor.require("tickets:read")
        async with self._uow_factory(Scope.platform_wide(), read_only=True) as uow:
            enquiry = await uow.enquiries.get(enquiry_id)
        if enquiry is None:
            raise NotFound("Enquiry not found.")
        return EnquiryView.of(enquiry)


@dataclass(frozen=True, slots=True)
class UpdateEnquiryCommand:
    enquiry_id: UUID
    status: str | None
    note: str | None


class UpdateEnquiry:
    def __init__(self, *, uow_factory: UnitOfWorkFactory, clock: Clock) -> None:
        self._uow_factory = uow_factory
        self._clock = clock

    async def __call__(self, actor: Principal, cmd: UpdateEnquiryCommand) -> EnquiryView:
        actor.require_realm(Realm.PLATFORM)
        actor.require("tickets:write")
        status = _parse(EnquiryStatus, cmd.status, "status")
        async with self._uow_factory(Scope.platform_wide()) as uow:
            before = await uow.enquiries.get(cmd.enquiry_id, for_update=True)
            if before is None:
                raise NotFound("Enquiry not found.")
            after = before.update(
                status=status, note=cmd.note, actor_id=actor.user_id, now=self._clock.now()
            )
            await uow.enquiries.save(after)
            uow.audit(
                audit.by(
                    actor,
                    "enquiry.updated",
                    target_type="enquiry",
                    target_id=after.id,
                    tenant_id=None,
                    reference=after.reference,
                    changes=audit.changes(
                        {"status": before.status.value}, {"status": after.status.value}
                    ),
                    # The note's text stays out of the trail; only whether it changed.
                    note_changed=after.note != before.note,
                )
            )
            await uow.commit()
        return EnquiryView.of(after)
