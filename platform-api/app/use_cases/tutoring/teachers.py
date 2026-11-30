"""Teachers as tutors: profiles, bookings, and recommending teachers to a learner.

- A teacher (``tutoring:offer``) writes a profile; a leader (``tutor:manage``) lists it or takes it
  down. Families only ever see listed profiles.
- Students, and parents for their own child (``tutoring:book``), request sessions. The tutor
  accepts or declines; either side can cancel before the start; the tutor records how it went;
  the family rates it. Every step tells the other side in their notifications.
- Recommendations rank the school's teachers for a learner, subject and topic and say why.
- A worker expires requests nobody answered before the start, and reminds both sides the day
  before an accepted session.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from app.domain.communication.inbox import Notification, NotificationKind
from app.domain.identity.roles import SchoolRole
from app.domain.identity.user import UserStatus
from app.domain.shared.errors import Conflict, NotFound, PermissionDenied, ValidationFailed
from app.domain.shared.value_objects import Page
from app.domain.tutoring.recommend import TeacherSignals, rank
from app.domain.tutoring.tutors import (
    Booking,
    BookingStatus,
    ProfileStatus,
    TutorProfile,
    Where,
)
from app.use_cases.shared import audit
from app.use_cases.shared.ports import Clock, Scope, UnitOfWork, UnitOfWorkFactory
from app.use_cases.shared.principal import Principal
from app.use_cases.tutoring.learners import MANAGE, learner_context, may_view

OFFER = "tutoring:offer"
BOOK = "tutoring:book"
MAX_OPEN_REQUESTS = 10
MAX_PAGE = 50
RECENT_TERMS = 3
REMIND_AHEAD = timedelta(hours=24)


@dataclass(frozen=True, slots=True)
class ProfileInput:
    headline: str
    bio: str
    specialisations: list[str]
    subject_ids: list[UUID]
    fee_minor: int
    modes: list[Where]


@dataclass(frozen=True, slots=True)
class SubjectRef:
    id: UUID
    name: str
    school_level: str


@dataclass(frozen=True, slots=True)
class ProfileView:
    user_id: UUID
    name: str
    headline: str
    bio: str
    specialisations: list[str]
    subjects: list[SubjectRef]
    levels: list[str]
    fee_minor: int
    currency: str
    modes: list[str]
    status: str
    review_note: str | None
    rating_average: float | None
    ratings: int


@dataclass(frozen=True, slots=True)
class BookingView:
    id: UUID
    tutor_id: UUID
    tutor_name: str
    learner_id: UUID
    learner_name: str
    requested_by: UUID
    subject_id: UUID
    subject: str
    topic: str
    starts_at: datetime
    minutes: int
    where: str
    note: str
    fee_minor: int
    currency: str
    status: str
    decline_reason: str | None
    rating: int | None
    review: str | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class RecommendationView:
    user_id: UUID
    name: str
    headline: str | None
    score: float
    reasons: list[str]
    can_book: bool
    fee_minor: int | None
    currency: str


async def _subjects(uow: UnitOfWork, ids: set[UUID]) -> dict[UUID, SubjectRef]:
    out: dict[UUID, SubjectRef] = {}
    for sid in sorted(ids):
        s = await uow.academics.get_subject(sid)
        if s is not None:
            out[sid] = SubjectRef(id=s.id, name=s.name, school_level=s.school_level.value)
    return out


async def _zone(uow: UnitOfWork, tenant_id: UUID) -> ZoneInfo:
    tenant = await uow.tenants.get(tenant_id)
    return ZoneInfo(tenant.timezone if tenant else "Africa/Lagos")


class TeacherTutoring:
    def __init__(self, *, uow_factory: UnitOfWorkFactory, clock: Clock) -> None:
        self._uow_factory = uow_factory
        self._clock = clock

    # ---- views ---------------------------------------------------------------------------------

    async def _profile_views(
        self, uow: UnitOfWork, profiles: list[TutorProfile]
    ) -> list[ProfileView]:
        names = await uow.users.school_names({p.user_id for p in profiles})
        subjects = await _subjects(uow, {s for p in profiles for s in p.subject_ids})
        ratings = await uow.tutoring.ratings({p.user_id for p in profiles})
        views = []
        for p in profiles:
            avg, count = ratings.get(p.user_id, (None, 0))
            views.append(
                ProfileView(
                    user_id=p.user_id,
                    name=names.get(p.user_id, ""),
                    headline=p.headline,
                    bio=p.bio,
                    specialisations=list(p.specialisations),
                    subjects=sorted(
                        (subjects[s] for s in p.subject_ids if s in subjects),
                        key=lambda r: (r.school_level, r.name),
                    ),
                    levels=sorted(p.levels),
                    fee_minor=p.fee_minor,
                    currency=p.currency,
                    modes=sorted(m.value for m in p.modes),
                    status=p.status.value,
                    review_note=p.review_note,
                    rating_average=avg if count else None,
                    ratings=count,
                )
            )
        return views

    async def _booking_views(self, uow: UnitOfWork, bookings: list[Booking]) -> list[BookingView]:
        names = await uow.users.school_names(
            {b.tutor_id for b in bookings} | {b.learner_id for b in bookings}
        )
        subjects = await _subjects(uow, {b.subject_id for b in bookings})
        return [
            BookingView(
                id=b.id,
                tutor_id=b.tutor_id,
                tutor_name=names.get(b.tutor_id, ""),
                learner_id=b.learner_id,
                learner_name=names.get(b.learner_id, ""),
                requested_by=b.requested_by,
                subject_id=b.subject_id,
                subject=subjects[b.subject_id].name if b.subject_id in subjects else "",
                topic=b.topic,
                starts_at=b.starts_at,
                minutes=b.minutes,
                where=b.where.value,
                note=b.note,
                fee_minor=b.fee_minor,
                currency=b.currency,
                status=b.status.value,
                decline_reason=b.decline_reason,
                rating=b.rating,
                review=b.review,
                created_at=b.created_at,
            )
            for b in bookings
        ]

    async def _notify(
        self, uow: UnitOfWork, booking: Booking, people: set[UUID], *, title: str, body: str
    ) -> None:
        now = self._clock.now()
        await uow.communication.notify(
            [
                Notification.new(
                    tenant_id=booking.tenant_id,
                    user_id=person,
                    kind=NotificationKind.GENERAL,
                    title=title,
                    body=body,
                    link_type="tutor_booking",
                    link_id=booking.id,
                    now=now,
                )
                for person in sorted(people, key=str)
            ]
        )

    async def _family(self, uow: UnitOfWork, booking: Booking) -> set[UUID]:
        parents = {g.parent_id for g in await uow.guardians.guardians_of(booking.learner_id)}
        return {booking.learner_id, booking.requested_by} | parents

    async def _when(self, uow: UnitOfWork, booking: Booking) -> str:
        local = booking.starts_at.astimezone(await _zone(uow, booking.tenant_id))
        return f"{local:%a %d %b, %H:%M}"

    # ---- profiles ------------------------------------------------------------------------------

    async def my_profile(self, actor: Principal) -> ProfileView | None:
        actor.require(OFFER)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            p = await uow.tutoring.get_profile(actor.user_id)
            return (await self._profile_views(uow, [p]))[0] if p else None

    async def save_my_profile(self, actor: Principal, data: ProfileInput) -> ProfileView:
        actor.require(OFFER)
        tenant = actor.school_tenant_id
        now = self._clock.now()
        async with self._uow_factory(Scope.tenant(tenant)) as uow:
            subjects = await _subjects(uow, set(data.subject_ids))
            if len(subjects) != len(set(data.subject_ids)):
                raise ValidationFailed(
                    "Choose your school's subjects.", details={"field": "subject_ids"}
                )
            levels = {s.school_level for s in subjects.values()}
            existing = await uow.tutoring.get_profile(actor.user_id, for_update=True)
            if existing is None:
                profile = TutorProfile.create(
                    tenant_id=tenant,
                    user_id=actor.user_id,
                    headline=data.headline,
                    bio=data.bio,
                    specialisations=data.specialisations,
                    subject_ids=set(subjects),
                    levels=levels,
                    fee_minor=data.fee_minor,
                    modes=set(data.modes),
                    now=now,
                )
            else:
                profile = existing
                profile.edit(
                    headline=data.headline,
                    bio=data.bio,
                    specialisations=data.specialisations,
                    subject_ids=set(subjects),
                    levels=levels,
                    fee_minor=data.fee_minor,
                    modes=set(data.modes),
                    now=now,
                )
            await uow.tutoring.save_profile(profile)
            uow.audit(
                audit.by(
                    actor,
                    "tutoring.profile_saved",
                    target_type="tutor_profile",
                    target_id=actor.user_id,
                    status=profile.status.value,
                    fee_minor=profile.fee_minor,
                    subjects=sorted(s.name for s in subjects.values()),
                )
            )
            view = (await self._profile_views(uow, [profile]))[0]
            await uow.commit()
            return view

    async def set_my_availability(self, actor: Principal, *, taking_bookings: bool) -> ProfileView:
        actor.require(OFFER)
        now = self._clock.now()
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            profile = await uow.tutoring.get_profile(actor.user_id, for_update=True)
            if profile is None:
                raise NotFound("You don't have a tutor profile yet.")
            if taking_bookings:
                profile.resume(now)
            else:
                profile.pause(now)
            await uow.tutoring.save_profile(profile)
            uow.audit(
                audit.by(
                    actor,
                    "tutoring.profile_resumed" if taking_bookings else "tutoring.profile_paused",
                    target_type="tutor_profile",
                    target_id=actor.user_id,
                )
            )
            view = (await self._profile_views(uow, [profile]))[0]
            await uow.commit()
            return view

    async def profiles(
        self, actor: Principal, *, status: ProfileStatus | None, subject_id: UUID | None
    ) -> list[ProfileView]:
        """Leaders see every profile; families see listed ones."""
        manager = actor.permissions.allows(MANAGE)
        if not manager:
            actor.require(BOOK)
            if status not in (None, ProfileStatus.LISTED):
                raise PermissionDenied("You can only see listed tutors.")
            status = ProfileStatus.LISTED
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            found = await uow.tutoring.profiles(
                statuses={status} if status else None, subject_id=subject_id
            )
            return await self._profile_views(uow, found)

    async def review(
        self, actor: Principal, user_id: UUID, *, approve: bool, note: str | None
    ) -> ProfileView:
        actor.require(MANAGE)
        now = self._clock.now()
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            profile = await uow.tutoring.get_profile(user_id, for_update=True)
            if profile is None:
                raise NotFound("Tutor profile not found.")
            if approve:
                profile.approve(actor.user_id, now)
                title, body = "Your tutor profile is listed", "Families can now book you."
            else:
                profile.remove(actor.user_id, note or "", now)
                title, body = "Your tutor profile was taken down", profile.review_note or ""
            await uow.tutoring.save_profile(profile)
            await uow.communication.notify(
                [
                    Notification.new(
                        tenant_id=profile.tenant_id,
                        user_id=user_id,
                        kind=NotificationKind.GENERAL,
                        title=title,
                        body=body,
                        link_type="tutor_profile",
                        link_id=user_id,
                        now=now,
                    )
                ]
            )
            uow.audit(
                audit.by(
                    actor,
                    "tutoring.profile_listed" if approve else "tutoring.profile_removed",
                    target_type="tutor_profile",
                    target_id=user_id,
                    note=profile.review_note,
                )
            )
            view = (await self._profile_views(uow, [profile]))[0]
            await uow.commit()
            return view

    # ---- bookings ------------------------------------------------------------------------------

    async def _learner(self, uow: UnitOfWork, actor: Principal, learner_id: UUID | None) -> UUID:
        actor.require(BOOK)
        if SchoolRole.STUDENT.value in actor.roles:
            if learner_id not in (None, actor.user_id):
                raise PermissionDenied("You can only book for yourself.")
            return actor.user_id
        if SchoolRole.PARENT.value in actor.roles:
            if learner_id is None:
                raise ValidationFailed(
                    "Choose which child this is for.", details={"field": "learner_id"}
                )
            if not await uow.guardians.is_guardian(actor.user_id, learner_id):
                raise PermissionDenied("You can only book for your own children.")
            return learner_id
        raise PermissionDenied("Tutoring is booked by students and their parents.")

    async def request(
        self,
        actor: Principal,
        *,
        tutor_id: UUID,
        learner_id: UUID | None,
        subject_id: UUID,
        topic: str,
        starts_at: datetime,
        minutes: int,
        where: Where,
        note: str,
    ) -> BookingView:
        tenant = actor.school_tenant_id
        now = self._clock.now()
        async with self._uow_factory(Scope.tenant(tenant)) as uow:
            learner = await self._learner(uow, actor, learner_id)
            profile = await uow.tutoring.get_profile(tutor_id, for_update=True)
            if profile is None or not profile.bookable:
                raise NotFound("Tutor not found.")
            booking = Booking.request(
                profile=profile,
                learner_id=learner,
                requested_by=actor.user_id,
                subject_id=subject_id,
                topic=topic,
                starts_at=starts_at,
                minutes=minutes,
                where=where,
                note=note,
                now=now,
            )
            open_ = await uow.tutoring.bookings(
                learner_ids={learner},
                statuses={BookingStatus.REQUESTED},
                cursor=None,
                limit=MAX_OPEN_REQUESTS,
            )
            if len(open_.items) >= MAX_OPEN_REQUESTS:
                raise Conflict(
                    "There are already 10 requests waiting for an answer.", code="too_many_requests"
                )
            if await uow.tutoring.overlaps(
                tutor_id, booking.starts_at, booking.ends_at, exclude=None
            ):
                raise Conflict(
                    "The teacher already has a session at that time. Choose another time.",
                    code="tutor_double_booked",
                )
            await uow.tutoring.add_booking(booking)
            view = (await self._booking_views(uow, [booking]))[0]
            when = await self._when(uow, booking)
            await self._notify(
                uow,
                booking,
                {tutor_id},
                title=f"Tutoring request: {view.subject}",
                body=f"{view.learner_name}, {when}, {booking.minutes} minutes. "
                f"Topic: {booking.topic}.",
            )
            uow.audit(
                audit.by(
                    actor,
                    "tutoring.booking_requested",
                    target_type="tutor_booking",
                    target_id=booking.id,
                    tutor_id=str(tutor_id),
                    learner_id=str(learner),
                    starts_at=booking.starts_at.isoformat(),
                )
            )
            await uow.commit()
        return view

    async def _booking_for(
        self, uow: UnitOfWork, actor: Principal, booking_id: UUID
    ) -> tuple[Booking, bool, bool]:
        """The booking, whether the actor is its tutor, and whether they're on the family side."""
        booking = await uow.tutoring.get_booking(booking_id, for_update=True)
        if booking is None:
            raise NotFound("Booking not found.")
        is_tutor = booking.tutor_id == actor.user_id
        is_family = actor.user_id in (booking.learner_id, booking.requested_by) or (
            SchoolRole.PARENT.value in actor.roles
            and await uow.guardians.is_guardian(actor.user_id, booking.learner_id)
        )
        if not (is_tutor or is_family):
            raise NotFound("Booking not found.")
        return booking, is_tutor, is_family

    async def decide(
        self, actor: Principal, booking_id: UUID, *, accept: bool, reason: str | None
    ) -> BookingView:
        now = self._clock.now()
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            booking, is_tutor, _ = await self._booking_for(uow, actor, booking_id)
            if not is_tutor:
                raise PermissionDenied("Only the tutor answers a request.")
            if accept:
                booking.accept(now)
                if await uow.tutoring.overlaps(
                    booking.tutor_id, booking.starts_at, booking.ends_at, exclude=booking.id
                ):
                    raise Conflict(
                        "You already have a session at that time.", code="tutor_double_booked"
                    )
            else:
                booking.decline(reason or "", now)
            await uow.tutoring.save_booking(booking)
            when = await self._when(uow, booking)
            await self._notify(
                uow,
                booking,
                await self._family(uow, booking),
                title="Tutoring confirmed" if accept else "Tutoring request declined",
                body=f"{when}: {booking.topic}."
                + ("" if accept else f" Reason: {booking.decline_reason}"),
            )
            uow.audit(
                audit.by(
                    actor,
                    "tutoring.booking_accepted" if accept else "tutoring.booking_declined",
                    target_type="tutor_booking",
                    target_id=booking.id,
                    reason=booking.decline_reason,
                )
            )
            view = (await self._booking_views(uow, [booking]))[0]
            await uow.commit()
            return view

    async def cancel(self, actor: Principal, booking_id: UUID) -> BookingView:
        now = self._clock.now()
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            booking, is_tutor, _ = await self._booking_for(uow, actor, booking_id)
            booking.cancel(actor.user_id, now)
            await uow.tutoring.save_booking(booking)
            others = {booking.tutor_id} if not is_tutor else await self._family(uow, booking)
            await self._notify(
                uow,
                booking,
                others - {actor.user_id},
                title="Tutoring cancelled",
                body=f"{await self._when(uow, booking)}: {booking.topic}.",
            )
            uow.audit(
                audit.by(
                    actor,
                    "tutoring.booking_cancelled",
                    target_type="tutor_booking",
                    target_id=booking.id,
                )
            )
            view = (await self._booking_views(uow, [booking]))[0]
            await uow.commit()
            return view

    async def finish(self, actor: Principal, booking_id: UUID, *, attended: bool) -> BookingView:
        now = self._clock.now()
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            booking, is_tutor, _ = await self._booking_for(uow, actor, booking_id)
            if not is_tutor:
                raise PermissionDenied("The tutor records how a session went.")
            booking.finish(attended=attended, now=now)
            await uow.tutoring.save_booking(booking)
            uow.audit(
                audit.by(
                    actor,
                    "tutoring.booking_completed" if attended else "tutoring.booking_missed",
                    target_type="tutor_booking",
                    target_id=booking.id,
                )
            )
            view = (await self._booking_views(uow, [booking]))[0]
            await uow.commit()
            return view

    async def rate(
        self, actor: Principal, booking_id: UUID, *, stars: int, review: str
    ) -> BookingView:
        now = self._clock.now()
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            booking, _, is_family = await self._booking_for(uow, actor, booking_id)
            if not is_family or actor.user_id == booking.tutor_id:
                raise PermissionDenied("The family rates a session.")
            booking.rate(stars, review, now)
            await uow.tutoring.save_booking(booking)
            uow.audit(
                audit.by(
                    actor,
                    "tutoring.booking_rated",
                    target_type="tutor_booking",
                    target_id=booking.id,
                    stars=stars,
                )
            )
            view = (await self._booking_views(uow, [booking]))[0]
            await uow.commit()
            return view

    async def bookings(
        self,
        actor: Principal,
        *,
        as_tutor: bool,
        learner_id: UUID | None,
        status: BookingStatus | None,
        cursor: str | None,
        limit: int,
    ) -> Page[BookingView]:
        size = min(max(limit, 1), MAX_PAGE)
        statuses = {status} if status else None
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            if as_tutor:
                actor.require(OFFER)
                page = await uow.tutoring.bookings(
                    tutor_id=actor.user_id, statuses=statuses, cursor=cursor, limit=size
                )
            else:
                if learner_id is not None:
                    learners = {await self._learner(uow, actor, learner_id)}
                elif SchoolRole.PARENT.value in actor.roles:
                    learners = {
                        g.student_id for g in await uow.guardians.children_of(actor.user_id)
                    }
                else:
                    learners = {await self._learner(uow, actor, None)}
                page = await uow.tutoring.bookings(
                    learner_ids=learners, statuses=statuses, cursor=cursor, limit=size
                )
            return Page(
                items=await self._booking_views(uow, page.items), next_cursor=page.next_cursor
            )

    # ---- recommendations -----------------------------------------------------------------------

    async def recommend(
        self, actor: Principal, *, learner_id: UUID | None, subject_id: UUID, topic: str
    ) -> list[RecommendationView]:
        target = learner_id or actor.user_id
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            if not await may_view(uow, actor, target):
                raise PermissionDenied("You can't see recommendations for this learner.")
            learner = await learner_context(uow, target, require_tutor=False)
            subject = learner.subjects.get(subject_id)
            if subject is None:
                raise ValidationFailed(
                    "Choose one of the class's subjects.", details={"field": "subject_id"}
                )
            own_teacher = await uow.academics.subject_teacher(learner.class_id, subject_id)
            level_teachers: set[UUID] = set()
            for cls in await uow.academics.list_classes(
                level=learner.school_level, include_inactive=False
            ):
                teacher = (await uow.academics.class_subject_teachers(cls.id)).get(subject_id)
                if teacher is not None:
                    level_teachers.add(teacher)
            listed = {
                p.user_id: p
                for p in await uow.tutoring.profiles(
                    statuses={ProfileStatus.LISTED}, subject_id=subject_id
                )
                if learner.school_level in p.levels
            }
            all_profiles = {
                p.user_id: p
                for p in await uow.tutoring.profiles(statuses=None, subject_id=subject_id)
            }
            candidates = (level_teachers | set(listed)) - {target}
            effectiveness = await self._effectiveness(uow, subject_id)
            ratings = await uow.tutoring.ratings(candidates)
            names = await uow.users.school_names(candidates)
            signals = []
            for uid in sorted(candidates, key=str):
                user = await uow.users.get(uid)
                if user is None or user.status is not UserStatus.ACTIVE:
                    continue
                profile = all_profiles.get(uid)
                eff, sheets = effectiveness.get(uid, (None, 0))
                avg, count = ratings.get(uid, (None, 0))
                signals.append(
                    TeacherSignals(
                        user_id=uid,
                        name=names.get(uid, ""),
                        teaches_learner_class=uid == own_teacher,
                        teaches_subject_at_level=uid in level_teachers,
                        specialisations=profile.specialisations if profile else (),
                        effectiveness=eff,
                        result_sheets=sheets,
                        rating_average=avg,
                        ratings=count,
                        listed=uid in listed,
                        fee_minor=listed[uid].fee_minor if uid in listed else None,
                        headline=profile.headline if profile and uid in listed else None,
                    )
                )
        ranked = rank(signals, subject=subject, topic=topic.strip()[:160])
        return [
            RecommendationView(
                user_id=r.signals.user_id,
                name=r.signals.name,
                headline=r.signals.headline,
                score=r.score,
                reasons=r.reasons,
                can_book=r.signals.listed,
                fee_minor=r.signals.fee_minor,
                currency="NGN",
            )
            for r in ranked
        ]

    async def _effectiveness(
        self, uow: UnitOfWork, subject_id: UUID
    ) -> dict[UUID, tuple[float, int]]:
        """Per teacher: mean points above other classes' approved results in this subject, over
        the school's last three terms, and how many sheets that rests on."""
        terms = []
        for session in await uow.academics.list_sessions():
            terms.extend(await uow.academics.list_terms(session.id))
        recent = [
            t.id for t in sorted(terms, key=lambda t: t.starts_on, reverse=True)[:RECENT_TERMS]
        ]
        sheets = [
            s for s in await uow.assessment.sheet_averages(recent) if s.subject_id == subject_id
        ]
        deltas: dict[UUID, list[float]] = {}
        for sheet in sheets:
            if sheet.submitted_by is None:
                continue
            others = [
                o.average
                for o in sheets
                if o.term_id == sheet.term_id and o.class_id != sheet.class_id
            ]
            if others:
                deltas.setdefault(sheet.submitted_by, []).append(
                    sheet.average - sum(others) / len(others)
                )
        return {uid: (round(sum(d) / len(d), 1), len(d)) for uid, d in deltas.items()}

    # ---- worker --------------------------------------------------------------------------------

    async def sweep(self, *, limit: int = 500) -> tuple[int, int]:
        """Expire requests nobody answered before the start, and remind both sides a day ahead
        of an accepted session. Safe on several workers (each booking is locked and re-checked).
        """
        now = self._clock.now()
        async with self._uow_factory(Scope.platform_wide(), read_only=True) as uow:
            stale = await uow.tutoring.stale_requests(now, limit)
            upcoming = await uow.tutoring.upcoming_unreminded(now + REMIND_AHEAD, limit)
        expired = reminded = 0
        for item in stale:
            async with self._uow_factory(Scope.tenant(item.tenant_id)) as uow:
                booking = await uow.tutoring.get_booking(item.id, for_update=True)
                if booking is None or booking.status is not BookingStatus.REQUESTED:
                    continue
                booking.expire(now)
                await uow.tutoring.save_booking(booking)
                await self._notify(
                    uow,
                    booking,
                    await self._family(uow, booking),
                    title="Tutoring request expired",
                    body=f"The teacher didn't answer before {await self._when(uow, booking)}. "
                    "Try another time or another teacher.",
                )
                uow.audit(
                    audit.system(
                        "tutoring.booking_expired",
                        target_type="tutor_booking",
                        target_id=booking.id,
                        tenant_id=booking.tenant_id,
                    )
                )
                await uow.commit()
                expired += 1
        for item in upcoming:
            async with self._uow_factory(Scope.tenant(item.tenant_id)) as uow:
                booking = await uow.tutoring.get_booking(item.id, for_update=True)
                if (
                    booking is None
                    or booking.status is not BookingStatus.ACCEPTED
                    or booking.reminded
                    or booking.starts_at <= now
                ):
                    continue
                booking.reminded = True
                await uow.tutoring.save_booking(booking)
                await self._notify(
                    uow,
                    booking,
                    await self._family(uow, booking) | {booking.tutor_id},
                    title="Tutoring tomorrow"
                    if booking.starts_at - now > timedelta(hours=12)
                    else "Tutoring soon",
                    body=f"{await self._when(uow, booking)}: {booking.topic}.",
                )
                # audit: not needed. A reminder notice; the booking itself is unchanged.
                await uow.commit()
                reminded += 1
        return expired, reminded
