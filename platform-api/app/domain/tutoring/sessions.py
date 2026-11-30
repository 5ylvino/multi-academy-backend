"""Tutor sessions, their turns and practice questions.

A session is one sitting on one topic. Turns are kept as written (never edited). The tutor can
set a multiple-choice question; the learner answers once and the answer counts towards mastery.

Only one tutor reply is worked out at a time per session: ``claim`` marks the session busy while
the model writes, so two quick taps can't spend twice or interleave turns.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from uuid import UUID

from app.domain.shared.entity import Entity
from app.domain.shared.errors import Conflict, ValidationFailed
from app.domain.shared.ids import new_id
from app.domain.tutoring.topics import TopicRef

MAX_TURNS = 200
MAX_MESSAGE = 2000
MAX_REPLY = 12_000
#: A claim older than this is treated as abandoned (the worker crashed mid-reply).
CLAIM_TIMEOUT = timedelta(minutes=3)
#: An open session with no turn for this long is ended when the learner starts another.
IDLE_AFTER = timedelta(hours=12)


class Mode(StrEnum):
    EXPLAIN = "explain"
    PRACTISE = "practise"
    EXAM_PREP = "exam_prep"


class SessionStatus(StrEnum):
    OPEN = "open"
    ENDED = "ended"


class Speaker(StrEnum):
    LEARNER = "learner"
    TUTOR = "tutor"


def check_message(text: str) -> str:
    clean = (text or "").strip()
    if not clean:
        raise ValidationFailed("Type a message first.", details={"field": "text"})
    if len(clean) > MAX_MESSAGE:
        raise ValidationFailed(
            f"Keep each message to {MAX_MESSAGE} characters.", details={"field": "text"}
        )
    return clean


@dataclass(kw_only=True, eq=False)
class TutorSession(Entity):
    tenant_id: UUID
    learner_id: UUID
    started_by: UUID
    topic: TopicRef
    school_level: str
    subject_id: UUID | None
    mode: Mode
    status: SessionStatus = SessionStatus.OPEN
    started_at: datetime
    last_turn_at: datetime
    turn_count: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    claimed_at: datetime | None = None

    @classmethod
    def start(
        cls,
        *,
        tenant_id: UUID,
        learner_id: UUID,
        started_by: UUID,
        topic: TopicRef,
        school_level: str,
        subject_id: UUID | None,
        mode: Mode,
        now: datetime,
    ) -> TutorSession:
        return cls(
            id=new_id(),
            tenant_id=tenant_id,
            learner_id=learner_id,
            started_by=started_by,
            topic=topic,
            school_level=school_level,
            subject_id=subject_id,
            mode=mode,
            started_at=now,
            last_turn_at=now,
        )

    def _require_open(self) -> None:
        if self.status is not SessionStatus.OPEN:
            raise Conflict("This session has ended. Start a new one.", code="session_ended")

    def claim(self, now: datetime, *, turns: int = 2) -> None:
        """Reserve the session for one exchange (the learner's message and the tutor's reply)."""
        self._require_open()
        if self.claimed_at is not None and now - self.claimed_at < CLAIM_TIMEOUT:
            raise Conflict("The tutor is still answering. Wait a moment.", code="tutor_busy")
        if self.turn_count + turns > MAX_TURNS:
            raise Conflict(
                "This session is full. Start a new one to carry on.", code="session_full"
            )
        self.claimed_at = now

    def release(self) -> None:
        self.claimed_at = None

    def record_exchange(
        self, *, turns: int, input_tokens: int, output_tokens: int, now: datetime
    ) -> None:
        self.turn_count += turns
        self.input_tokens += max(0, input_tokens)
        self.output_tokens += max(0, output_tokens)
        self.last_turn_at = now
        self.claimed_at = None

    def end(self) -> None:
        self._require_open()
        self.status = SessionStatus.ENDED
        self.claimed_at = None

    def idle(self, now: datetime) -> bool:
        return self.status is SessionStatus.OPEN and now - self.last_turn_at >= IDLE_AFTER


@dataclass(frozen=True, slots=True)
class Turn:
    session_id: UUID
    seq: int
    speaker: Speaker
    text: str
    created_at: datetime
    question_id: UUID | None = None


@dataclass(kw_only=True, eq=False)
class PracticeQuestion(Entity):
    tenant_id: UUID
    session_id: UUID
    learner_id: UUID
    stem: str
    choices: list[str]
    answer_index: int
    explanation: str
    difficulty: int
    asked_at: datetime
    chosen_index: int | None = None
    correct: bool | None = None
    answered_at: datetime | None = None
    hints: list[str] = field(default_factory=list)

    @classmethod
    def create(
        cls,
        *,
        tenant_id: UUID,
        session_id: UUID,
        learner_id: UUID,
        stem: str,
        choices: list[str],
        answer_index: int,
        explanation: str,
        difficulty: int,
        now: datetime,
    ) -> PracticeQuestion:
        options = [c.strip()[:500] for c in choices if c and c.strip()]
        if not stem.strip() or not 2 <= len(options) <= 5 or len(set(options)) != len(options):
            raise ValidationFailed("The tutor wrote a question that can't be used.")
        if not 0 <= answer_index < len(options):
            raise ValidationFailed("The tutor wrote a question that can't be used.")
        return cls(
            id=new_id(),
            tenant_id=tenant_id,
            session_id=session_id,
            learner_id=learner_id,
            stem=stem.strip()[:2000],
            choices=options,
            answer_index=answer_index,
            explanation=explanation.strip()[:4000],
            difficulty=min(3, max(1, difficulty)),
            asked_at=now,
        )

    @property
    def answered(self) -> bool:
        return self.chosen_index is not None

    def answer(self, choice: int, now: datetime) -> bool:
        if self.answered:
            raise Conflict("You've already answered this question.", code="already_answered")
        if not 0 <= choice < len(self.choices):
            raise ValidationFailed("Pick one of the choices.", details={"field": "choice"})
        self.chosen_index = choice
        self.correct = choice == self.answer_index
        self.answered_at = now
        return self.correct
