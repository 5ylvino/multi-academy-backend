"""Teachers who offer tutoring, and their bookings.

A teacher writes a tutor profile (subjects, levels, specialisations, fee per hour); a school
leader approves it before families can see it. Students and parents request a session; the
tutor accepts or declines; after it happens the tutor marks it done (or a no-show) and the family
rates it. Ratings feed teacher recommendations.

Fees are agreed between the family and the school; this records them but takes no payment.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from uuid import UUID

from app.domain.shared.entity import Entity
from app.domain.shared.errors import Conflict, PermissionDenied, ValidationFailed
from app.domain.shared.ids import new_id

MAX_SPECIALISATIONS = 10
MAX_SUBJECTS = 15
MAX_FEE_MINOR = 10_000_000  # ₦100,000 an hour
MIN_MINUTES = 30
MAX_MINUTES = 180
BOOK_AHEAD_MIN = timedelta(hours=1)
BOOK_AHEAD_MAX = timedelta(days=60)
LEVELS = frozenset({"nursery", "primary", "secondary"})


class ProfileStatus(StrEnum):
    PENDING = "pending"  # waiting for a leader
    LISTED = "listed"  # families can see and book
    PAUSED = "paused"  # the tutor stopped taking bookings for now
    REMOVED = "removed"  # a leader took it down


class Where(StrEnum):
    IN_PERSON = "in_person"
    ONLINE = "online"


class BookingStatus(StrEnum):
    REQUESTED = "requested"
    ACCEPTED = "accepted"
    DECLINED = "declined"
    CANCELLED = "cancelled"
    EXPIRED = "expired"
    COMPLETED = "completed"
    NO_SHOW = "no_show"


def _text(value: str | None, limit: int, field_name: str, *, required: bool = False) -> str:
    clean = " ".join((value or "").split()) if limit <= 200 else (value or "").strip()
    if required and not clean:
        raise ValidationFailed("This can't be empty.", details={"field": field_name})
    if len(clean) > limit:
        raise ValidationFailed(f"Keep this to {limit} characters.", details={"field": field_name})
    return clean


def clean_specialisations(values: list[str]) -> tuple[str, ...]:
    out: list[str] = []
    seen: set[str] = set()
    for v in values:
        s = " ".join(v.split())[:60]
        if s and s.casefold() not in seen:
            seen.add(s.casefold())
            out.append(s)
    if len(out) > MAX_SPECIALISATIONS:
        raise ValidationFailed(
            f"List up to {MAX_SPECIALISATIONS} specialisations.",
            details={"field": "specialisations"},
        )
    return tuple(out)


@dataclass(kw_only=True)
class TutorProfile:
    tenant_id: UUID
    user_id: UUID
    headline: str
    bio: str
    specialisations: tuple[str, ...]
    subject_ids: frozenset[UUID]
    levels: frozenset[str]
    fee_minor: int
    currency: str = "NGN"
    modes: frozenset[Where]
    status: ProfileStatus = ProfileStatus.PENDING
    reviewed_by: UUID | None = None
    reviewed_at: datetime | None = None
    review_note: str | None = None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def create(
        cls,
        *,
        tenant_id: UUID,
        user_id: UUID,
        headline: str,
        bio: str,
        specialisations: list[str],
        subject_ids: set[UUID],
        levels: set[str],
        fee_minor: int,
        modes: set[Where],
        now: datetime,
    ) -> TutorProfile:
        p = cls(
            tenant_id=tenant_id,
            user_id=user_id,
            headline="",
            bio="",
            specialisations=(),
            subject_ids=frozenset(),
            levels=frozenset(),
            fee_minor=0,
            modes=frozenset(),
            created_at=now,
            updated_at=now,
        )
        p.edit(
            headline=headline,
            bio=bio,
            specialisations=specialisations,
            subject_ids=subject_ids,
            levels=levels,
            fee_minor=fee_minor,
            modes=modes,
            now=now,
        )
        return p

    def edit(
        self,
        *,
        headline: str,
        bio: str,
        specialisations: list[str],
        subject_ids: set[UUID],
        levels: set[str],
        fee_minor: int,
        modes: set[Where],
        now: datetime,
    ) -> None:
        if not subject_ids or len(subject_ids) > MAX_SUBJECTS:
            raise ValidationFailed(
                f"Choose between 1 and {MAX_SUBJECTS} subjects.", details={"field": "subject_ids"}
            )
        if not levels or not levels <= LEVELS:
            raise ValidationFailed("Choose the levels you tutor.", details={"field": "levels"})
        if not modes:
            raise ValidationFailed(
                "Say whether you tutor in person, online or both.", details={"field": "modes"}
            )
        if not 0 <= fee_minor <= MAX_FEE_MINOR:
            raise ValidationFailed("That fee isn't allowed.", details={"field": "fee_minor"})
        self.headline = _text(headline, 120, "headline", required=True)
        self.bio = _text(bio, 2000, "bio")
        self.specialisations = clean_specialisations(specialisations)
        self.subject_ids = frozenset(subject_ids)
        self.levels = frozenset(levels)
        self.fee_minor = fee_minor
        self.modes = frozenset(modes)
        self.updated_at = now
        # A profile a leader took down goes back for review when the teacher changes it.
        if self.status is ProfileStatus.REMOVED:
            self.status = ProfileStatus.PENDING
            self.review_note = None

    def approve(self, by: UUID, now: datetime) -> None:
        if self.status is not ProfileStatus.PENDING:
            raise Conflict(
                "Only a profile waiting for review can be approved.", code="profile_not_pending"
            )
        if by == self.user_id:
            raise PermissionDenied("Someone else must approve your own tutor profile.")
        self.status = ProfileStatus.LISTED
        self.reviewed_by, self.reviewed_at, self.review_note = by, now, None

    def remove(self, by: UUID, note: str, now: datetime) -> None:
        if self.status is ProfileStatus.REMOVED:
            raise Conflict("This profile is already taken down.", code="profile_removed")
        reason = _text(note, 300, "note", required=True)
        self.status = ProfileStatus.REMOVED
        self.reviewed_by, self.reviewed_at, self.review_note = by, now, reason

    def pause(self, now: datetime) -> None:
        if self.status is not ProfileStatus.LISTED:
            raise Conflict("Only a listed profile can be paused.", code="profile_not_listed")
        self.status, self.updated_at = ProfileStatus.PAUSED, now

    def resume(self, now: datetime) -> None:
        if self.status is not ProfileStatus.PAUSED:
            raise Conflict("Only a paused profile can be resumed.", code="profile_not_paused")
        self.status, self.updated_at = ProfileStatus.LISTED, now

    @property
    def bookable(self) -> bool:
        return self.status is ProfileStatus.LISTED


@dataclass(kw_only=True, eq=False)
class Booking(Entity):
    tenant_id: UUID
    tutor_id: UUID
    learner_id: UUID
    requested_by: UUID
    subject_id: UUID
    topic: str
    starts_at: datetime
    minutes: int
    where: Where
    note: str
    fee_minor: int
    currency: str
    status: BookingStatus = BookingStatus.REQUESTED
    created_at: datetime
    decided_at: datetime | None = None
    decline_reason: str | None = None
    cancelled_by: UUID | None = None
    finished_at: datetime | None = None
    rating: int | None = None
    review: str | None = None
    rated_at: datetime | None = None
    reminded: bool = field(default=False)

    @property
    def ends_at(self) -> datetime:
        return self.starts_at + timedelta(minutes=self.minutes)

    @classmethod
    def request(
        cls,
        *,
        profile: TutorProfile,
        learner_id: UUID,
        requested_by: UUID,
        subject_id: UUID,
        topic: str,
        starts_at: datetime,
        minutes: int,
        where: Where,
        note: str,
        now: datetime,
    ) -> Booking:
        if not profile.bookable:
            raise Conflict(
                "This teacher isn't taking bookings right now.", code="tutor_unavailable"
            )
        if profile.user_id in (learner_id, requested_by):
            raise ValidationFailed("You can't book yourself.")
        if subject_id not in profile.subject_ids:
            raise ValidationFailed(
                "This teacher doesn't tutor that subject.", details={"field": "subject_id"}
            )
        if where not in profile.modes:
            raise ValidationFailed(
                "This teacher doesn't tutor that way.", details={"field": "where"}
            )
        if not MIN_MINUTES <= minutes <= MAX_MINUTES or minutes % 15:
            raise ValidationFailed(
                f"Sessions run {MIN_MINUTES} to {MAX_MINUTES} minutes, in steps of 15.",
                details={"field": "minutes"},
            )
        if starts_at.tzinfo is None:
            raise ValidationFailed(
                "Give the time with its time zone.", details={"field": "starts_at"}
            )
        if not now + BOOK_AHEAD_MIN <= starts_at <= now + BOOK_AHEAD_MAX:
            raise ValidationFailed(
                "Book at least an hour ahead and within 60 days.", details={"field": "starts_at"}
            )
        return cls(
            id=new_id(),
            tenant_id=profile.tenant_id,
            tutor_id=profile.user_id,
            learner_id=learner_id,
            requested_by=requested_by,
            subject_id=subject_id,
            topic=_text(topic, 160, "topic", required=True),
            starts_at=starts_at,
            minutes=minutes,
            where=where,
            note=_text(note, 500, "note"),
            fee_minor=profile.fee_minor * minutes // 60,
            currency=profile.currency,
            created_at=now,
        )

    def _require(self, *allowed: BookingStatus) -> None:
        if self.status not in allowed:
            raise Conflict(
                f"This booking is {self.status.value.replace('_', ' ')}.", code="booking_state"
            )

    def accept(self, now: datetime) -> None:
        self._require(BookingStatus.REQUESTED)
        if now >= self.starts_at:
            raise Conflict("This booking's time has passed.", code="booking_past")
        self.status, self.decided_at = BookingStatus.ACCEPTED, now

    def decline(self, reason: str, now: datetime) -> None:
        self._require(BookingStatus.REQUESTED)
        self.decline_reason = _text(reason, 300, "reason", required=True)
        self.status, self.decided_at = BookingStatus.DECLINED, now

    def cancel(self, by: UUID, now: datetime) -> None:
        self._require(BookingStatus.REQUESTED, BookingStatus.ACCEPTED)
        if now >= self.starts_at:
            raise Conflict(
                "This booking has started; the tutor records how it went.", code="booking_past"
            )
        self.status, self.cancelled_by, self.decided_at = BookingStatus.CANCELLED, by, now

    def expire(self, now: datetime) -> None:
        self._require(BookingStatus.REQUESTED)
        self.status, self.decided_at = BookingStatus.EXPIRED, now

    def finish(self, *, attended: bool, now: datetime) -> None:
        self._require(BookingStatus.ACCEPTED)
        if now < self.starts_at:
            raise Conflict("This session hasn't started yet.", code="booking_not_started")
        self.status = BookingStatus.COMPLETED if attended else BookingStatus.NO_SHOW
        self.finished_at = now

    def rate(self, stars: int, review: str, now: datetime) -> None:
        self._require(BookingStatus.COMPLETED)
        if self.rating is not None:
            raise Conflict("You've already rated this session.", code="already_rated")
        if not 1 <= stars <= 5:
            raise ValidationFailed("Rate from 1 to 5 stars.", details={"field": "stars"})
        self.rating, self.review, self.rated_at = stars, _text(review, 500, "review") or None, now
