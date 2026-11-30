"""The AI tutor: school settings, sessions, turns, practice questions, mastery and daily usage
(tenant-scoped), plus video guides shared by every school (no personal data)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.persistence.sqlalchemy.base import Base


def _user_fk(column: str, name: str, ondelete: str = "CASCADE") -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["tenant_id", column],
        ["school_users.tenant_id", "school_users.id"],
        name=name,
        ondelete=ondelete,
    )


class TutorSettingsRow(Base):
    __tablename__ = "tutor_settings"

    tenant_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    daily_messages: Mapped[int] = mapped_column(SmallInteger, server_default=text("40"))
    parents_may_use: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name="fk_tutor_settings_tenant", ondelete="CASCADE"
        ),
        CheckConstraint("daily_messages BETWEEN 5 AND 500", name="daily_messages_range"),
    )


class TutorSessionRow(Base):
    __tablename__ = "tutor_sessions"

    tenant_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    learner_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    started_by: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    grade: Mapped[str] = mapped_column(String(40))
    subject: Mapped[str] = mapped_column(String(80))
    topic: Mapped[str] = mapped_column(String(160))
    school_level: Mapped[str] = mapped_column(String(16))
    subject_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))
    mode: Mapped[str] = mapped_column(String(12))
    status: Mapped[str] = mapped_column(String(8))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_turn_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    turn_count: Mapped[int] = mapped_column(SmallInteger, server_default=text("0"))
    input_tokens: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    output_tokens: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        _user_fk("learner_id", "fk_tutor_sessions_learner"),
        _user_fk("started_by", "fk_tutor_sessions_started_by"),
        CheckConstraint("mode IN ('explain', 'practise', 'exam_prep')", name="mode_known"),
        CheckConstraint("status IN ('open', 'ended')", name="status_known"),
        CheckConstraint("turn_count BETWEEN 0 AND 200", name="turn_count_range"),
        CheckConstraint("status = 'open' OR claimed_at IS NULL", name="no_claim_when_ended"),
        Index("ix_tutor_sessions_learner", "tenant_id", "learner_id", "last_turn_at", "id"),
    )


class TutorTurnRow(Base):
    """Append-only for the app role."""

    __tablename__ = "tutor_turns"

    tenant_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    session_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    seq: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    speaker: Mapped[str] = mapped_column(String(8))
    text: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    question_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "session_id"],
            ["tutor_sessions.tenant_id", "tutor_sessions.id"],
            name="fk_tutor_turns_session",
            ondelete="CASCADE",
        ),
        CheckConstraint("speaker IN ('learner', 'tutor')", name="speaker_known"),
        CheckConstraint("seq >= 1", name="seq_positive"),
        CheckConstraint("length(text) BETWEEN 1 AND 12000", name="text_length"),
    )


class TutorQuestionRow(Base):
    __tablename__ = "tutor_questions"

    tenant_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    session_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    learner_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    stem: Mapped[str] = mapped_column(Text)
    choices: Mapped[list[str]] = mapped_column(JSONB)
    answer_index: Mapped[int] = mapped_column(SmallInteger)
    explanation: Mapped[str] = mapped_column(Text)
    difficulty: Mapped[int] = mapped_column(SmallInteger)
    asked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    chosen_index: Mapped[int | None] = mapped_column(SmallInteger)
    correct: Mapped[bool | None] = mapped_column(Boolean)
    answered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "session_id"],
            ["tutor_sessions.tenant_id", "tutor_sessions.id"],
            name="fk_tutor_questions_session",
            ondelete="CASCADE",
        ),
        _user_fk("learner_id", "fk_tutor_questions_learner"),
        CheckConstraint("difficulty BETWEEN 1 AND 3", name="difficulty_range"),
        CheckConstraint(
            "jsonb_typeof(choices) = 'array' AND jsonb_array_length(choices) BETWEEN 2 AND 5",
            name="choices_shape",
        ),
        CheckConstraint(
            "answer_index >= 0 AND answer_index < jsonb_array_length(choices)",
            name="answer_in_choices",
        ),
        CheckConstraint(
            "(chosen_index IS NULL) = (answered_at IS NULL) "
            "AND (chosen_index IS NULL) = (correct IS NULL)",
            name="answered_together",
        ),
        Index("ix_tutor_questions_session", "tenant_id", "session_id", "asked_at"),
    )


class TutorMasteryRow(Base):
    __tablename__ = "tutor_mastery"

    tenant_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    learner_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    subject_key: Mapped[str] = mapped_column(String(80), primary_key=True)
    topic_key: Mapped[str] = mapped_column(String(160), primary_key=True)
    subject: Mapped[str] = mapped_column(String(80))
    topic: Mapped[str] = mapped_column(String(160))
    attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    correct: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    score: Mapped[float] = mapped_column(Numeric(5, 2, asdecimal=False), server_default="0")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        _user_fk("learner_id", "fk_tutor_mastery_learner"),
        CheckConstraint("score BETWEEN 0 AND 100", name="score_range"),
        CheckConstraint("correct BETWEEN 0 AND attempts", name="correct_le_attempts"),
    )


class TutorUsageRow(Base):
    __tablename__ = "tutor_usage"

    tenant_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    learner_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    messages: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    input_tokens: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    output_tokens: Mapped[int] = mapped_column(Integer, server_default=text("0"))

    __table_args__ = (
        _user_fk("learner_id", "fk_tutor_usage_learner"),
        Index("ix_tutor_usage_day", "tenant_id", "day"),
    )


class VideoGuideRow(Base):
    """Shared by every school. Holds a topic and public videos only, never a learner."""

    __tablename__ = "tutoring_video_guides"

    topic_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    grade: Mapped[str] = mapped_column(String(40))
    subject: Mapped[str] = mapped_column(String(80))
    topic: Mapped[str] = mapped_column(String(160))
    intro: Mapped[str] = mapped_column(Text)
    picks: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    search_phrases: Mapped[list[str]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    model: Mapped[str] = mapped_column(String(80))
    generated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("jsonb_typeof(picks) = 'array'", name="picks_array"),
        CheckConstraint("jsonb_array_length(picks) <= 5", name="at_most_five"),
    )
