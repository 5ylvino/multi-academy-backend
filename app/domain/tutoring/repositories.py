from __future__ import annotations

from datetime import date, datetime
from typing import Protocol
from uuid import UUID

from app.domain.shared.value_objects import Page
from app.domain.tutoring.limits import DailyUsage, TutorSettings
from app.domain.tutoring.mastery import Mastery
from app.domain.tutoring.sessions import PracticeQuestion, SessionStatus, Turn, TutorSession
from app.domain.tutoring.tutors import Booking, BookingStatus, ProfileStatus, TutorProfile
from app.domain.tutoring.videos import VideoGuide


class TutoringRepository(Protocol):
    """Learner data, inside the current tenant."""

    async def settings(self) -> TutorSettings: ...

    async def save_settings(self, settings: TutorSettings) -> None: ...

    async def add_session(self, session: TutorSession) -> None: ...

    async def get_session(
        self, session_id: UUID, *, for_update: bool = False
    ) -> TutorSession | None: ...

    async def save_session(self, session: TutorSession) -> None: ...

    async def list_sessions(
        self,
        learner_id: UUID,
        *,
        status: SessionStatus | None,
        cursor: str | None,
        limit: int,
    ) -> Page[TutorSession]: ...

    async def open_sessions(self, learner_id: UUID) -> list[TutorSession]: ...

    async def add_turns(self, turns: list[Turn]) -> None: ...

    async def turns(self, session_id: UUID, *, last: int | None = None) -> list[Turn]:
        """Oldest first; with ``last``, only the most recent ones."""
        ...

    async def add_question(self, question: PracticeQuestion) -> None: ...

    async def get_question(
        self, question_id: UUID, *, for_update: bool = False
    ) -> PracticeQuestion | None: ...

    async def save_question(self, question: PracticeQuestion) -> None: ...

    async def questions(self, session_id: UUID) -> list[PracticeQuestion]: ...

    async def mastery(self, learner_id: UUID, *, subject: str | None = None) -> list[Mastery]: ...

    async def get_mastery(
        self, learner_id: UUID, subject: str, topic: str, *, for_update: bool = False
    ) -> Mastery | None: ...

    async def save_mastery(self, mastery: Mastery) -> None: ...

    async def usage(self, learner_id: UUID, day: date) -> DailyUsage: ...

    async def add_usage(
        self, learner_id: UUID, day: date, *, messages: int, input_tokens: int, output_tokens: int
    ) -> None: ...

    async def school_usage(self, since: date) -> tuple[int, int, int, int]:
        """Learners, messages, input and output tokens since a day, for the whole school."""
        ...

    # ---- teacher tutors ------------------------------------------------------------------------

    async def get_profile(
        self, user_id: UUID, *, for_update: bool = False
    ) -> TutorProfile | None: ...

    async def save_profile(self, profile: TutorProfile) -> None:
        """Insert or update."""
        ...

    async def profiles(
        self, *, statuses: set[ProfileStatus] | None, subject_id: UUID | None = None
    ) -> list[TutorProfile]: ...

    async def add_booking(self, booking: Booking) -> None:
        """Raises ``Conflict`` (``tutor_double_booked``) if it overlaps an accepted booking."""
        ...

    async def get_booking(
        self, booking_id: UUID, *, for_update: bool = False
    ) -> Booking | None: ...

    async def save_booking(self, booking: Booking) -> None:
        """Raises ``Conflict`` (``tutor_double_booked``) if accepting overlaps another booking."""
        ...

    async def bookings(
        self,
        *,
        tutor_id: UUID | None = None,
        learner_ids: set[UUID] | None = None,
        statuses: set[BookingStatus] | None = None,
        cursor: str | None,
        limit: int,
    ) -> Page[Booking]: ...

    async def overlaps(
        self, tutor_id: UUID, starts_at: datetime, ends_at: datetime, *, exclude: UUID | None
    ) -> bool:
        """Whether the tutor has an accepted booking overlapping this time."""
        ...

    async def stale_requests(self, now: datetime, limit: int) -> list[Booking]:
        """Requested bookings whose start has passed, across schools (platform scope)."""
        ...

    async def upcoming_unreminded(self, until: datetime, limit: int) -> list[Booking]:
        """Accepted bookings starting before ``until`` with no reminder yet (platform scope)."""
        ...

    async def ratings(self, tutor_ids: set[UUID]) -> dict[UUID, tuple[float, int]]:
        """Average rating and count per tutor."""
        ...


class VideoGuideRepository(Protocol):
    """Shared across every school: picks hold no personal data."""

    async def get(self, topic_key: str) -> VideoGuide | None: ...

    async def save(self, guide: VideoGuide, *, now: datetime) -> None: ...
