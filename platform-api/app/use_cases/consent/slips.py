"""Consent slips.

Leaders with ``consent:manage`` in a section draft slips for its classes and send them; parents
(``consent:respond``) agree or decline for their own children until the reply-by time; students
see their own. Leaders see every answer, class teachers (``consent:read``) the answers for their
class, so the trip list is always current.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from app.domain.academics.structure import SchoolClass
from app.domain.communication.inbox import Notification, NotificationKind
from app.domain.consent.slips import Answer, Reply, Slip, SlipKind, SlipStatus
from app.domain.identity.roles import Realm, SchoolRole
from app.domain.shared.errors import Conflict, NotFound, PermissionDenied, ValidationFailed
from app.domain.shared.value_objects import Page
from app.use_cases.academics.sections import scope_of
from app.use_cases.shared import audit
from app.use_cases.shared.ports import Clock, Scope, UnitOfWork, UnitOfWorkFactory
from app.use_cases.shared.principal import Principal

MANAGE = "consent:manage"
READ = "consent:read"
RESPOND = "consent:respond"
MAX_PAGE = 100


@dataclass(frozen=True, slots=True)
class SlipInput:
    title: str
    details: str
    kind: SlipKind
    class_ids: frozenset[UUID]
    respond_by: datetime
    event_on: date | None = None


@dataclass(frozen=True, slots=True)
class ReplyView:
    student_id: UUID
    student_name: str
    class_id: UUID
    answer: str
    answered_by: UUID | None
    answered_by_name: str | None
    answered_at: datetime | None
    note: str | None


@dataclass(frozen=True, slots=True)
class SlipView:
    id: UUID
    title: str
    details: str
    kind: str
    school_level: str
    class_ids: list[UUID]
    event_on: date | None
    respond_by: datetime
    status: str
    accepting: bool
    created_by: UUID
    created_at: datetime
    sent_at: datetime | None
    closed_at: datetime | None
    given: int
    declined: int
    pending: int
    replies: list[ReplyView] | None = None


@dataclass(frozen=True, slots=True)
class FamilySlipView:
    id: UUID
    title: str
    details: str
    kind: str
    event_on: date | None
    respond_by: datetime
    status: str
    student_id: UUID
    student_name: str
    answer: str
    answered_at: datetime | None
    note: str | None
    can_answer: bool


def _view(
    s: Slip, now: datetime, tally: dict[Answer, int], replies: list[ReplyView] | None = None
) -> SlipView:
    return SlipView(
        id=s.id,
        title=s.title,
        details=s.details,
        kind=s.kind.value,
        school_level=s.school_level,
        class_ids=sorted(s.class_ids, key=str),
        event_on=s.event_on,
        respond_by=s.respond_by,
        status=s.status.value,
        accepting=s.accepting(now),
        created_by=s.created_by,
        created_at=s.created_at,
        sent_at=s.sent_at,
        closed_at=s.closed_at,
        given=tally.get(Answer.GIVEN, 0),
        declined=tally.get(Answer.DECLINED, 0),
        pending=tally.get(Answer.PENDING, 0),
        replies=replies,
    )


class ConsentSlips:
    def __init__(self, *, uow_factory: UnitOfWorkFactory, clock: Clock) -> None:
        self._uow_factory = uow_factory
        self._clock = clock

    # ---- leaders -------------------------------------------------------------------------------

    async def create(self, actor: Principal, data: SlipInput) -> SlipView:
        actor.require_realm(Realm.SCHOOL)
        actor.require(MANAGE)
        now = self._clock.now()
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            level = await self._level_of(uow, actor, data.class_ids)
            slip = Slip.draft(
                tenant_id=actor.school_tenant_id,
                school_level=level,
                by=actor.user_id,
                now=now,
                title=data.title,
                details=data.details,
                kind=data.kind,
                class_ids=data.class_ids,
                event_on=data.event_on,
                respond_by=data.respond_by,
            )
            await uow.consent.add_slip(slip)
            uow.audit(
                audit.by(
                    actor,
                    "consent.slip_drafted",
                    target_type="consent_slip",
                    target_id=slip.id,
                    title=slip.title,
                    kind=slip.kind.value,
                )
            )
            await uow.commit()
        return _view(slip, now, {})

    async def update(self, actor: Principal, slip_id: UUID, data: SlipInput) -> SlipView:
        actor.require_realm(Realm.SCHOOL)
        actor.require(MANAGE)
        now = self._clock.now()
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            slip = await self._managed(uow, actor, slip_id)
            level = await self._level_of(uow, actor, data.class_ids)
            slip.revise(
                title=data.title,
                details=data.details,
                kind=data.kind,
                school_level=level,
                class_ids=data.class_ids,
                event_on=data.event_on,
                respond_by=data.respond_by,
                now=now,
            )
            await uow.consent.save_slip(slip)
            uow.audit(
                audit.by(
                    actor,
                    "consent.slip_updated",
                    target_type="consent_slip",
                    target_id=slip.id,
                    title=slip.title,
                )
            )
            await uow.commit()
        return _view(slip, now, {})

    async def send(self, actor: Principal, slip_id: UUID) -> SlipView:
        """Fix the students it asks about (the classes' current students) and tell parents."""
        actor.require_realm(Realm.SCHOOL)
        actor.require(MANAGE)
        now = self._clock.now()
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            slip = await self._managed(uow, actor, slip_id)
            term = await uow.academics.current_term()
            if term is None:
                raise ValidationFailed("Set the current term first.", code="no_current_term")
            replies: list[Reply] = []
            for class_id in sorted(slip.class_ids, key=str):
                for e in await uow.academics.roster(class_id, term.session_id):
                    replies.append(
                        Reply(slip_id=slip.id, student_id=e.student_id, class_id=class_id)
                    )
            if not replies:
                raise ValidationFailed(
                    "These classes have no students this session.", code="no_students"
                )
            slip.send(now)
            await uow.consent.save_slip(slip)
            await uow.consent.add_replies(replies)
            await uow.communication.notify(
                await self._notices(
                    uow,
                    slip,
                    {r.student_id for r in replies},
                    title=f"Consent needed: {slip.title}",
                    now=now,
                )
            )
            uow.audit(
                audit.by(
                    actor,
                    "consent.slip_sent",
                    target_type="consent_slip",
                    target_id=slip.id,
                    title=slip.title,
                    students=len(replies),
                    respond_by=slip.respond_by.isoformat(),
                )
            )
            await uow.commit()
        return _view(slip, now, {Answer.PENDING: len(replies)})

    async def remind(self, actor: Principal, slip_id: UUID) -> SlipView:
        """Remind parents who haven't answered yet (at most once a day)."""
        actor.require_realm(Realm.SCHOOL)
        actor.require(MANAGE)
        now = self._clock.now()
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            slip = await self._managed(uow, actor, slip_id, drafts=False)
            slip.note_reminder(now)
            replies = await uow.consent.replies(slip.id)
            waiting = {r.student_id for r in replies if r.answer is Answer.PENDING}
            await uow.consent.save_slip(slip)
            await uow.communication.notify(
                await self._notices(
                    uow, slip, waiting, title=f"Reminder, consent needed: {slip.title}", now=now
                )
            )
            uow.audit(
                audit.by(
                    actor,
                    "consent.parents_reminded",
                    target_type="consent_slip",
                    target_id=slip.id,
                    students=len(waiting),
                )
            )
            tally = (await uow.consent.tally([slip.id])).get(slip.id, {})
            await uow.commit()
        return _view(slip, now, tally)

    async def close(self, actor: Principal, slip_id: UUID) -> SlipView:
        return await self._finish(actor, slip_id, cancel=False)

    async def cancel(self, actor: Principal, slip_id: UUID) -> SlipView:
        return await self._finish(actor, slip_id, cancel=True)

    async def _finish(self, actor: Principal, slip_id: UUID, *, cancel: bool) -> SlipView:
        actor.require_realm(Realm.SCHOOL)
        actor.require(MANAGE)
        now = self._clock.now()
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            slip = await self._managed(uow, actor, slip_id)
            was_sent = slip.status is SlipStatus.OPEN
            if cancel:
                slip.cancel(now)
            else:
                slip.close(now)
            await uow.consent.save_slip(slip)
            if cancel and was_sent:
                students = {r.student_id for r in await uow.consent.replies(slip.id)}
                await uow.communication.notify(
                    await self._notices(
                        uow, slip, students, title=f"Cancelled: {slip.title}", now=now
                    )
                )
            uow.audit(
                audit.by(
                    actor,
                    "consent.slip_cancelled" if cancel else "consent.slip_closed",
                    target_type="consent_slip",
                    target_id=slip.id,
                    title=slip.title,
                )
            )
            tally = (await uow.consent.tally([slip.id])).get(slip.id, {})
            await uow.commit()
        return _view(slip, now, tally)

    async def get(self, actor: Principal, slip_id: UUID) -> SlipView:
        """The slip with its answers: every class for leaders, their own class for a class
        teacher."""
        actor.require_realm(Realm.SCHOOL)
        actor.require(READ)
        now = self._clock.now()
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            slip = await uow.consent.get_slip(slip_id)
            if slip is None:
                raise NotFound("Consent slip not found.")
            scope = await scope_of(uow, actor)
            classes = await self._visible_classes(uow, actor, slip)
            if classes is None:
                scope.require(slip.school_level)
            elif not classes:
                raise NotFound("Consent slip not found.")
            replies = [
                r
                for r in await uow.consent.replies(slip.id)
                if classes is None or r.class_id in classes
            ]
            names = await uow.users.school_names(
                {r.student_id for r in replies} | {r.answered_by for r in replies if r.answered_by}
            )
        tally: dict[Answer, int] = {}
        for r in replies:
            tally[r.answer] = tally.get(r.answer, 0) + 1
        views = sorted(
            (
                ReplyView(
                    student_id=r.student_id,
                    student_name=names.get(r.student_id, ""),
                    class_id=r.class_id,
                    answer=r.answer.value,
                    answered_by=r.answered_by,
                    answered_by_name=names.get(r.answered_by) if r.answered_by else None,
                    answered_at=r.answered_at,
                    note=r.note,
                )
                for r in replies
            ),
            key=lambda v: (v.student_name.lower(), str(v.student_id)),
        )
        return _view(slip, now, tally, views)

    async def list_slips(
        self,
        actor: Principal,
        *,
        status: SlipStatus | None,
        cursor: str | None,
        limit: int = 50,
    ) -> Page[SlipView]:
        actor.require_realm(Realm.SCHOOL)
        actor.require(MANAGE)
        now = self._clock.now()
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            page = await uow.consent.list_slips(
                levels=(await scope_of(uow, actor)).level_filter(),
                status=status,
                cursor=cursor,
                limit=max(1, min(limit, MAX_PAGE)),
            )
            tallies = await uow.consent.tally([s.id for s in page.items])
        return Page(
            items=[_view(s, now, tallies.get(s.id, {})) for s in page.items],
            next_cursor=page.next_cursor,
        )

    # ---- families ------------------------------------------------------------------------------

    async def for_family(self, actor: Principal) -> list[FamilySlipView]:
        """Slips about a parent's children, or a student's own, newest first."""
        actor.require_realm(Realm.SCHOOL)
        actor.require(READ)
        now = self._clock.now()
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            students: set[UUID] = set()
            if SchoolRole.STUDENT.value in actor.roles:
                students.add(actor.user_id)
            if SchoolRole.PARENT.value in actor.roles:
                students |= {c.student_id for c in await uow.guardians.children_of(actor.user_id)}
            rows = await uow.consent.slips_for_students(students, 200)
            names = await uow.users.school_names({r.student_id for _, r in rows})
        may_answer = actor.permissions.allows(RESPOND) and SchoolRole.PARENT.value in actor.roles
        return [
            FamilySlipView(
                id=s.id,
                title=s.title,
                details=s.details,
                kind=s.kind.value,
                event_on=s.event_on,
                respond_by=s.respond_by,
                status=s.status.value,
                student_id=r.student_id,
                student_name=names.get(r.student_id, ""),
                answer=r.answer.value,
                answered_at=r.answered_at,
                note=r.note,
                can_answer=may_answer and r.student_id != actor.user_id and s.accepting(now),
            )
            for s, r in rows
        ]

    async def respond(
        self,
        actor: Principal,
        slip_id: UUID,
        *,
        student_id: UUID,
        agree: bool,
        note: str | None,
    ) -> FamilySlipView:
        actor.require_realm(Realm.SCHOOL)
        actor.require(RESPOND)
        now = self._clock.now()
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            if SchoolRole.PARENT.value not in actor.roles or not await uow.guardians.is_guardian(
                actor.user_id, student_id
            ):
                raise PermissionDenied("Only a parent of this student can answer.")
            slip = await uow.consent.get_slip(slip_id, for_update=True)
            reply = await uow.consent.get_reply(slip_id, student_id, for_update=True)
            if slip is None or reply is None:
                raise NotFound("Consent slip not found.")
            if not slip.accepting(now):
                raise Conflict("Replies to this slip are closed.", code="slip_not_open")
            before = reply.answer
            reply.give(agree=agree, by=actor.user_id, note=note, now=now)
            await uow.consent.save_reply(reply)
            uow.audit(
                audit.by(
                    actor,
                    "consent.answered",
                    target_type="consent_slip",
                    target_id=slip.id,
                    student_id=str(student_id),
                    answer=reply.answer.value,
                    previous=before.value,
                )
            )
            names = await uow.users.school_names({student_id})
            await uow.commit()
        return FamilySlipView(
            id=slip.id,
            title=slip.title,
            details=slip.details,
            kind=slip.kind.value,
            event_on=slip.event_on,
            respond_by=slip.respond_by,
            status=slip.status.value,
            student_id=student_id,
            student_name=names.get(student_id, ""),
            answer=reply.answer.value,
            answered_at=reply.answered_at,
            note=reply.note,
            can_answer=True,
        )

    # ---- helpers -------------------------------------------------------------------------------

    @staticmethod
    async def _level_of(uow: UnitOfWork, actor: Principal, class_ids: frozenset[UUID]) -> str:
        classes: list[SchoolClass] = []
        for class_id in sorted(class_ids, key=str):
            cls = await uow.academics.get_class(class_id)
            if cls is None or not cls.active:
                raise ValidationFailed(
                    "Pick active classes from your school.", details={"field": "class_ids"}
                )
            classes.append(cls)
        levels = {c.school_level.value for c in classes}
        if len(levels) != 1:
            raise ValidationFailed(
                "Send one slip per level (nursery, primary or secondary).",
                details={"field": "class_ids"},
            )
        level = levels.pop()
        (await scope_of(uow, actor)).require(level)
        return level

    @staticmethod
    async def _managed(
        uow: UnitOfWork, actor: Principal, slip_id: UUID, *, drafts: bool = True
    ) -> Slip:
        slip = await uow.consent.get_slip(slip_id, for_update=True)
        if slip is None:
            raise NotFound("Consent slip not found.")
        (await scope_of(uow, actor)).require(slip.school_level)
        if not drafts and slip.status is SlipStatus.DRAFT:
            raise Conflict("Send the slip first.", code="slip_not_open")
        return slip

    @staticmethod
    async def _visible_classes(uow: UnitOfWork, actor: Principal, slip: Slip) -> set[UUID] | None:
        """None: every class (a leader). Otherwise the slip's classes this person teaches."""
        if actor.permissions.allows(MANAGE):
            return None
        out = set()
        for class_id in slip.class_ids:
            cls = await uow.academics.get_class(class_id)
            if cls is not None and cls.class_teacher_id == actor.user_id:
                out.add(class_id)
        if not out:
            raise PermissionDenied("For the school's leaders and the class teachers.")
        return out

    @staticmethod
    async def _notices(
        uow: UnitOfWork, slip: Slip, students: set[UUID], *, title: str, now: datetime
    ) -> list[Notification]:
        parents: set[UUID] = set()
        for student_id in sorted(students, key=str):
            parents |= {g.parent_id for g in await uow.guardians.guardians_of(student_id)}
        tenant = await uow.tenants.get(slip.tenant_id)
        zone = ZoneInfo(tenant.timezone if tenant else "Africa/Lagos")
        body = f"Please reply by {slip.respond_by.astimezone(zone):%d %b %Y, %H:%M}."
        if slip.event_on:
            body = f"For {slip.event_on:%d %b %Y}. " + body
        return [
            Notification.new(
                tenant_id=slip.tenant_id,
                user_id=parent,
                kind=NotificationKind.GENERAL,
                title=title[:200],
                body=body,
                link_type="consent_slip",
                link_id=slip.id,
                now=now,
            )
            for parent in sorted(parents, key=str)
        ]


__all__ = ["ConsentSlips", "FamilySlipView", "ReplyView", "SlipInput", "SlipView"]
