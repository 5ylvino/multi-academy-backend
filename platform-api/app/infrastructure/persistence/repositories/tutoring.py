from __future__ import annotations

import base64
from datetime import date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.shared.errors import Conflict, ValidationFailed
from app.domain.shared.value_objects import Page
from app.domain.tutoring.limits import DailyUsage, TutorSettings
from app.domain.tutoring.mastery import Mastery
from app.domain.tutoring.sessions import (
    Mode,
    PracticeQuestion,
    SessionStatus,
    Speaker,
    Turn,
    TutorSession,
)
from app.domain.tutoring.topics import TopicRef
from app.domain.tutoring.tutors import (
    Booking,
    BookingStatus,
    ProfileStatus,
    TutorProfile,
    Where,
)
from app.domain.tutoring.videos import Purpose, VideoGuide, VideoPick
from app.infrastructure.persistence.models.tutoring import (
    TutorBookingRow,
    TutorMasteryRow,
    TutorProfileRow,
    TutorQuestionRow,
    TutorSessionRow,
    TutorSettingsRow,
    TutorTurnRow,
    TutorUsageRow,
    VideoGuideRow,
)
from app.infrastructure.persistence.repositories.scope_state import ScopeState


def _encode(value: UUID) -> str:
    return base64.urlsafe_b64encode(value.bytes).decode().rstrip("=")


def _decode(cursor: str) -> UUID:
    try:
        return UUID(bytes=base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
    except (ValueError, TypeError) as exc:
        raise ValidationFailed("Cursor is not valid.", details={"field": "cursor"}) from exc


def _session(r: TutorSessionRow) -> TutorSession:
    return TutorSession(
        id=r.id,
        tenant_id=r.tenant_id,
        learner_id=r.learner_id,
        started_by=r.started_by,
        topic=TopicRef(grade=r.grade, subject=r.subject, topic=r.topic),
        school_level=r.school_level,
        subject_id=r.subject_id,
        mode=Mode(r.mode),
        status=SessionStatus(r.status),
        started_at=r.started_at,
        last_turn_at=r.last_turn_at,
        turn_count=r.turn_count,
        input_tokens=r.input_tokens,
        output_tokens=r.output_tokens,
        claimed_at=r.claimed_at,
    )


def _question(r: TutorQuestionRow) -> PracticeQuestion:
    return PracticeQuestion(
        id=r.id,
        tenant_id=r.tenant_id,
        session_id=r.session_id,
        learner_id=r.learner_id,
        stem=r.stem,
        choices=list(r.choices),
        answer_index=r.answer_index,
        explanation=r.explanation,
        difficulty=r.difficulty,
        asked_at=r.asked_at,
        chosen_index=r.chosen_index,
        correct=r.correct,
        answered_at=r.answered_at,
    )


_DOUBLE_BOOKED = "The teacher already has a session at that time. Choose another time."


def _profile(r: TutorProfileRow) -> TutorProfile:
    return TutorProfile(
        tenant_id=r.tenant_id,
        user_id=r.user_id,
        headline=r.headline,
        bio=r.bio,
        specialisations=tuple(r.specialisations),
        subject_ids=frozenset(r.subject_ids),
        levels=frozenset(r.levels),
        fee_minor=r.fee_minor,
        currency=r.currency,
        modes=frozenset(Where(m) for m in r.modes),
        status=ProfileStatus(r.status),
        reviewed_by=r.reviewed_by,
        reviewed_at=r.reviewed_at,
        review_note=r.review_note,
        created_at=r.created_at,
        updated_at=r.updated_at,
    )


def _booking(r: TutorBookingRow) -> Booking:
    return Booking(
        id=r.id,
        tenant_id=r.tenant_id,
        tutor_id=r.tutor_id,
        learner_id=r.learner_id,
        requested_by=r.requested_by,
        subject_id=r.subject_id,
        topic=r.topic,
        starts_at=r.starts_at,
        minutes=r.minutes,
        where=Where(r.location),
        note=r.note,
        fee_minor=r.fee_minor,
        currency=r.currency,
        status=BookingStatus(r.status),
        created_at=r.created_at,
        decided_at=r.decided_at,
        decline_reason=r.decline_reason,
        cancelled_by=r.cancelled_by,
        finished_at=r.finished_at,
        rating=r.rating,
        review=r.review,
        rated_at=r.rated_at,
        reminded=r.reminded,
    )


def _booking_values(b: Booking) -> dict[str, Any]:
    return {
        "status": b.status.value,
        "decided_at": b.decided_at,
        "decline_reason": b.decline_reason,
        "cancelled_by": b.cancelled_by,
        "finished_at": b.finished_at,
        "rating": b.rating,
        "review": b.review,
        "rated_at": b.rated_at,
        "reminded": b.reminded,
    }


def _mastery(r: TutorMasteryRow) -> Mastery:
    return Mastery(
        tenant_id=r.tenant_id,
        learner_id=r.learner_id,
        subject=r.subject,
        topic=r.topic,
        attempts=r.attempts,
        correct=r.correct,
        score=float(r.score),
        updated_at=r.updated_at,
    )


class SqlTutoringRepository:
    def __init__(self, session: AsyncSession, scope: ScopeState) -> None:
        self._s = session
        self._scope = scope

    @property
    def _tid(self) -> UUID:
        if self._scope.tenant_id is None:
            raise RuntimeError("Tutoring needs a tenant scope.")
        return self._scope.tenant_id

    # ---- settings ------------------------------------------------------------------------------

    async def settings(self) -> TutorSettings:
        row = await self._s.get(TutorSettingsRow, self._tid)
        if row is None:
            return TutorSettings()
        return TutorSettings(daily_messages=row.daily_messages, parents_may_use=row.parents_may_use)

    async def save_settings(self, settings: TutorSettings) -> None:
        values = {
            "daily_messages": settings.daily_messages,
            "parents_may_use": settings.parents_may_use,
        }
        stmt = insert(TutorSettingsRow).values(tenant_id=self._tid, **values)
        await self._s.execute(stmt.on_conflict_do_update(index_elements=["tenant_id"], set_=values))

    # ---- sessions ------------------------------------------------------------------------------

    async def add_session(self, session: TutorSession) -> None:
        self._s.add(
            TutorSessionRow(
                tenant_id=self._tid,
                id=session.id,
                learner_id=session.learner_id,
                started_by=session.started_by,
                grade=session.topic.grade,
                subject=session.topic.subject,
                topic=session.topic.topic,
                school_level=session.school_level,
                subject_id=session.subject_id,
                mode=session.mode.value,
                status=session.status.value,
                started_at=session.started_at,
                last_turn_at=session.last_turn_at,
                turn_count=session.turn_count,
                input_tokens=session.input_tokens,
                output_tokens=session.output_tokens,
                claimed_at=session.claimed_at,
            )
        )
        await self._s.flush()

    async def get_session(
        self, session_id: UUID, *, for_update: bool = False
    ) -> TutorSession | None:
        stmt = select(TutorSessionRow).where(
            TutorSessionRow.tenant_id == self._tid, TutorSessionRow.id == session_id
        )
        if for_update:
            stmt = stmt.with_for_update()
        row = await self._s.scalar(stmt)
        return _session(row) if row else None

    async def save_session(self, session: TutorSession) -> None:
        row = await self._s.get(TutorSessionRow, (self._tid, session.id))
        if row is None:
            raise RuntimeError("Session vanished.")
        row.status = session.status.value
        row.last_turn_at = session.last_turn_at
        row.turn_count = session.turn_count
        row.input_tokens = session.input_tokens
        row.output_tokens = session.output_tokens
        row.claimed_at = session.claimed_at
        await self._s.flush()

    async def list_sessions(
        self,
        learner_id: UUID,
        *,
        status: SessionStatus | None,
        cursor: str | None,
        limit: int,
    ) -> Page[TutorSession]:
        t = TutorSessionRow
        stmt = select(t).where(t.tenant_id == self._tid, t.learner_id == learner_id)
        if status is not None:
            stmt = stmt.where(t.status == status.value)
        if cursor:
            stmt = stmt.where(t.id < _decode(cursor))
        rows = list(await self._s.scalars(stmt.order_by(t.id.desc()).limit(limit + 1)))
        more = len(rows) > limit
        rows = rows[:limit]
        return Page(
            items=[_session(r) for r in rows],
            next_cursor=_encode(rows[-1].id) if more and rows else None,
        )

    async def open_sessions(self, learner_id: UUID) -> list[TutorSession]:
        t = TutorSessionRow
        rows = await self._s.scalars(
            select(t)
            .where(t.tenant_id == self._tid, t.learner_id == learner_id, t.status == "open")
            .order_by(t.last_turn_at)
            .with_for_update()
        )
        return [_session(r) for r in rows]

    # ---- turns ---------------------------------------------------------------------------------

    async def add_turns(self, turns: list[Turn]) -> None:
        for t in turns:
            self._s.add(
                TutorTurnRow(
                    tenant_id=self._tid,
                    session_id=t.session_id,
                    seq=t.seq,
                    speaker=t.speaker.value,
                    text=t.text,
                    created_at=t.created_at,
                    question_id=t.question_id,
                )
            )
        await self._s.flush()

    async def turns(self, session_id: UUID, *, last: int | None = None) -> list[Turn]:
        t = TutorTurnRow
        stmt = select(t).where(t.tenant_id == self._tid, t.session_id == session_id)
        if last is not None:
            stmt = stmt.order_by(t.seq.desc()).limit(last)
            rows = list(reversed(list(await self._s.scalars(stmt))))
        else:
            rows = list(await self._s.scalars(stmt.order_by(t.seq)))
        return [
            Turn(
                session_id=r.session_id,
                seq=r.seq,
                speaker=Speaker(r.speaker),
                text=r.text,
                created_at=r.created_at,
                question_id=r.question_id,
            )
            for r in rows
        ]

    # ---- practice questions --------------------------------------------------------------------

    async def add_question(self, question: PracticeQuestion) -> None:
        self._s.add(
            TutorQuestionRow(
                tenant_id=self._tid,
                id=question.id,
                session_id=question.session_id,
                learner_id=question.learner_id,
                stem=question.stem,
                choices=question.choices,
                answer_index=question.answer_index,
                explanation=question.explanation,
                difficulty=question.difficulty,
                asked_at=question.asked_at,
            )
        )
        await self._s.flush()

    async def get_question(
        self, question_id: UUID, *, for_update: bool = False
    ) -> PracticeQuestion | None:
        stmt = select(TutorQuestionRow).where(
            TutorQuestionRow.tenant_id == self._tid, TutorQuestionRow.id == question_id
        )
        if for_update:
            stmt = stmt.with_for_update()
        row = await self._s.scalar(stmt)
        return _question(row) if row else None

    async def save_question(self, question: PracticeQuestion) -> None:
        row = await self._s.get(TutorQuestionRow, (self._tid, question.id))
        if row is None:
            raise RuntimeError("Question vanished.")
        row.chosen_index = question.chosen_index
        row.correct = question.correct
        row.answered_at = question.answered_at
        await self._s.flush()

    async def questions(self, session_id: UUID) -> list[PracticeQuestion]:
        q = TutorQuestionRow
        rows = await self._s.scalars(
            select(q)
            .where(q.tenant_id == self._tid, q.session_id == session_id)
            .order_by(q.asked_at)
        )
        return [_question(r) for r in rows]

    # ---- mastery -------------------------------------------------------------------------------

    async def mastery(self, learner_id: UUID, *, subject: str | None = None) -> list[Mastery]:
        m = TutorMasteryRow
        stmt = select(m).where(m.tenant_id == self._tid, m.learner_id == learner_id)
        if subject is not None:
            stmt = stmt.where(m.subject_key == subject.casefold())
        rows = await self._s.scalars(stmt.order_by(m.subject_key, m.topic_key))
        return [_mastery(r) for r in rows]

    async def get_mastery(
        self, learner_id: UUID, subject: str, topic: str, *, for_update: bool = False
    ) -> Mastery | None:
        m = TutorMasteryRow
        stmt = select(m).where(
            m.tenant_id == self._tid,
            m.learner_id == learner_id,
            m.subject_key == subject.casefold(),
            m.topic_key == topic.casefold(),
        )
        if for_update:
            stmt = stmt.with_for_update()
        row = await self._s.scalar(stmt)
        return _mastery(row) if row else None

    async def save_mastery(self, mastery: Mastery) -> None:
        values: dict[str, Any] = {
            "subject": mastery.subject,
            "topic": mastery.topic,
            "attempts": mastery.attempts,
            "correct": mastery.correct,
            "score": mastery.score,
            "updated_at": mastery.updated_at,
        }
        stmt = insert(TutorMasteryRow).values(
            tenant_id=self._tid,
            learner_id=mastery.learner_id,
            subject_key=mastery.subject.casefold(),
            topic_key=mastery.topic.casefold(),
            **values,
        )
        await self._s.execute(
            stmt.on_conflict_do_update(
                index_elements=["tenant_id", "learner_id", "subject_key", "topic_key"], set_=values
            )
        )

    # ---- usage ---------------------------------------------------------------------------------

    async def usage(self, learner_id: UUID, day: date) -> DailyUsage:
        row = await self._s.get(TutorUsageRow, (self._tid, learner_id, day))
        if row is None:
            return DailyUsage()
        return DailyUsage(
            messages=row.messages, input_tokens=row.input_tokens, output_tokens=row.output_tokens
        )

    async def add_usage(
        self, learner_id: UUID, day: date, *, messages: int, input_tokens: int, output_tokens: int
    ) -> None:
        u = TutorUsageRow
        stmt = insert(u).values(
            tenant_id=self._tid,
            learner_id=learner_id,
            day=day,
            messages=messages,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )
        await self._s.execute(
            stmt.on_conflict_do_update(
                index_elements=["tenant_id", "learner_id", "day"],
                set_={
                    "messages": u.messages + stmt.excluded.messages,
                    "input_tokens": u.input_tokens + stmt.excluded.input_tokens,
                    "output_tokens": u.output_tokens + stmt.excluded.output_tokens,
                },
            )
        )

    async def school_usage(self, since: date) -> tuple[int, int, int, int]:
        u = TutorUsageRow
        row = (
            await self._s.execute(
                select(
                    func.count(func.distinct(u.learner_id)),
                    func.coalesce(func.sum(u.messages), 0),
                    func.coalesce(func.sum(u.input_tokens), 0),
                    func.coalesce(func.sum(u.output_tokens), 0),
                ).where(u.tenant_id == self._tid, u.day >= since)
            )
        ).one()
        return int(row[0]), int(row[1]), int(row[2]), int(row[3])

    # ---- teacher tutors ------------------------------------------------------------------------

    async def get_profile(self, user_id: UUID, *, for_update: bool = False) -> TutorProfile | None:
        stmt = select(TutorProfileRow).where(
            TutorProfileRow.tenant_id == self._tid, TutorProfileRow.user_id == user_id
        )
        if for_update:
            stmt = stmt.with_for_update()
        row = await self._s.scalar(stmt)
        return _profile(row) if row else None

    async def save_profile(self, profile: TutorProfile) -> None:
        values: dict[str, Any] = {
            "headline": profile.headline,
            "bio": profile.bio,
            "specialisations": list(profile.specialisations),
            "subject_ids": sorted(profile.subject_ids),
            "levels": sorted(profile.levels),
            "modes": sorted(m.value for m in profile.modes),
            "fee_minor": profile.fee_minor,
            "currency": profile.currency,
            "status": profile.status.value,
            "reviewed_by": profile.reviewed_by,
            "reviewed_at": profile.reviewed_at,
            "review_note": profile.review_note,
            "updated_at": profile.updated_at,
        }
        stmt = insert(TutorProfileRow).values(
            tenant_id=self._tid, user_id=profile.user_id, created_at=profile.created_at, **values
        )
        await self._s.execute(
            stmt.on_conflict_do_update(index_elements=["tenant_id", "user_id"], set_=values)
        )

    async def profiles(
        self, *, statuses: set[ProfileStatus] | None, subject_id: UUID | None = None
    ) -> list[TutorProfile]:
        t = TutorProfileRow
        stmt = select(t).where(t.tenant_id == self._tid)
        if statuses is not None:
            stmt = stmt.where(t.status.in_(sorted(s.value for s in statuses)))
        if subject_id is not None:
            stmt = stmt.where(t.subject_ids.contains([subject_id]))
        rows = await self._s.scalars(stmt.order_by(t.updated_at.desc(), t.user_id))
        return [_profile(r) for r in rows]

    async def add_booking(self, booking: Booking) -> None:
        self._s.add(
            TutorBookingRow(
                tenant_id=self._tid,
                id=booking.id,
                tutor_id=booking.tutor_id,
                learner_id=booking.learner_id,
                requested_by=booking.requested_by,
                subject_id=booking.subject_id,
                topic=booking.topic,
                starts_at=booking.starts_at,
                ends_at=booking.ends_at,
                minutes=booking.minutes,
                location=booking.where.value,
                note=booking.note,
                fee_minor=booking.fee_minor,
                currency=booking.currency,
                created_at=booking.created_at,
                **_booking_values(booking),
            )
        )
        try:
            await self._s.flush()
        except IntegrityError as exc:
            raise Conflict(_DOUBLE_BOOKED, code="tutor_double_booked") from exc

    async def get_booking(self, booking_id: UUID, *, for_update: bool = False) -> Booking | None:
        stmt = select(TutorBookingRow).where(
            TutorBookingRow.tenant_id == self._tid, TutorBookingRow.id == booking_id
        )
        if for_update:
            stmt = stmt.with_for_update()
        row = await self._s.scalar(stmt)
        return _booking(row) if row else None

    async def save_booking(self, booking: Booking) -> None:
        b = TutorBookingRow
        try:
            await self._s.execute(
                update(b)
                .where(b.tenant_id == booking.tenant_id, b.id == booking.id)
                .values(**_booking_values(booking))
            )
        except IntegrityError as exc:
            raise Conflict(_DOUBLE_BOOKED, code="tutor_double_booked") from exc

    async def bookings(
        self,
        *,
        tutor_id: UUID | None = None,
        learner_ids: set[UUID] | None = None,
        statuses: set[BookingStatus] | None = None,
        cursor: str | None,
        limit: int,
    ) -> Page[Booking]:
        b = TutorBookingRow
        stmt = select(b).where(b.tenant_id == self._tid)
        if tutor_id is not None:
            stmt = stmt.where(b.tutor_id == tutor_id)
        if learner_ids is not None:
            if not learner_ids:
                return Page(items=[], next_cursor=None)
            stmt = stmt.where(b.learner_id.in_(sorted(learner_ids)))
        if statuses:
            stmt = stmt.where(b.status.in_(sorted(s.value for s in statuses)))
        if cursor:
            stmt = stmt.where(b.id < _decode(cursor))
        rows = list(await self._s.scalars(stmt.order_by(b.id.desc()).limit(limit + 1)))
        more = len(rows) > limit
        rows = rows[:limit]
        return Page(
            items=[_booking(r) for r in rows],
            next_cursor=_encode(rows[-1].id) if more and rows else None,
        )

    async def overlaps(
        self, tutor_id: UUID, starts_at: datetime, ends_at: datetime, *, exclude: UUID | None
    ) -> bool:
        b = TutorBookingRow
        stmt = select(func.count()).where(
            b.tenant_id == self._tid,
            b.tutor_id == tutor_id,
            b.status == BookingStatus.ACCEPTED.value,
            b.starts_at < ends_at,
            b.ends_at > starts_at,
        )
        if exclude is not None:
            stmt = stmt.where(b.id != exclude)
        return bool(await self._s.scalar(stmt))

    async def stale_requests(self, now: datetime, limit: int) -> list[Booking]:
        b = TutorBookingRow
        rows = await self._s.scalars(
            select(b)
            .where(b.status == BookingStatus.REQUESTED.value, b.starts_at <= now)
            .order_by(b.starts_at)
            .limit(limit)
        )
        return [_booking(r) for r in rows]

    async def upcoming_unreminded(self, until: datetime, limit: int) -> list[Booking]:
        b = TutorBookingRow
        rows = await self._s.scalars(
            select(b)
            .where(
                b.status == BookingStatus.ACCEPTED.value,
                b.reminded.is_(False),
                b.starts_at <= until,
            )
            .order_by(b.starts_at)
            .limit(limit)
        )
        return [_booking(r) for r in rows]

    async def ratings(self, tutor_ids: set[UUID]) -> dict[UUID, tuple[float, int]]:
        if not tutor_ids:
            return {}
        b = TutorBookingRow
        rows = await self._s.execute(
            select(b.tutor_id, func.avg(b.rating), func.count(b.rating))
            .where(
                b.tenant_id == self._tid,
                b.tutor_id.in_(sorted(tutor_ids)),
                b.rating.is_not(None),
            )
            .group_by(b.tutor_id)
        )
        return {r[0]: (round(float(r[1]), 2), int(r[2])) for r in rows}


def _pick(p: dict[str, Any]) -> VideoPick:
    return VideoPick(
        video_id=str(p["video_id"]),
        title=str(p["title"]),
        channel=str(p.get("channel", "")),
        duration_seconds=p.get("duration_seconds"),
        purpose=Purpose(p.get("purpose", Purpose.START_HERE.value)),
        how_to_use=str(p.get("how_to_use", "")),
        focus_on=tuple(str(f) for f in p.get("focus_on", [])),
    )


class SqlVideoGuideRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def get(self, topic_key: str) -> VideoGuide | None:
        row = await self._s.get(VideoGuideRow, topic_key)
        if row is None:
            return None
        return VideoGuide(
            topic=TopicRef(grade=row.grade, subject=row.subject, topic=row.topic),
            intro=row.intro,
            picks=[_pick(p) for p in row.picks],
            search_phrases=[str(s) for s in row.search_phrases],
            model=row.model,
            generated_at=row.generated_at,
            expires_at=row.expires_at,
        )

    async def save(self, guide: VideoGuide, *, now: datetime) -> None:
        values: dict[str, Any] = {
            "grade": guide.topic.grade,
            "subject": guide.topic.subject,
            "topic": guide.topic.topic,
            "intro": guide.intro,
            "picks": [
                {
                    "video_id": p.video_id,
                    "title": p.title,
                    "channel": p.channel,
                    "duration_seconds": p.duration_seconds,
                    "purpose": p.purpose.value,
                    "how_to_use": p.how_to_use,
                    "focus_on": list(p.focus_on),
                }
                for p in guide.picks
            ],
            "search_phrases": guide.search_phrases,
            "model": guide.model,
            "generated_at": guide.generated_at,
            "expires_at": guide.expires_at,
        }
        stmt = insert(VideoGuideRow).values(topic_key=guide.topic.key, **values)
        # Two schools asking at once both build a guide; the newer one wins, and only if the
        # stored one has gone stale, so a fresh guide is never replaced by a racing copy.
        await self._s.execute(
            stmt.on_conflict_do_update(
                index_elements=["topic_key"],
                set_=values,
                where=VideoGuideRow.expires_at <= now,
            )
        )
