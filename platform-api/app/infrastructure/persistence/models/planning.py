"""Timetables, the school calendar and lesson notes. Tenant-scoped.

The two "no overlap" rules for periods (within a class, and for a teacher across classes) are
GiST exclusion constraints created in migration 0024; SQLAlchemy can't describe them here.
"""

from __future__ import annotations

from datetime import date, datetime
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.persistence.sqlalchemy.base import Base


class PeriodRow(Base):
    __tablename__ = "timetable_periods"

    tenant_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    term_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    class_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    day: Mapped[int] = mapped_column(SmallInteger)
    start_minute: Mapped[int] = mapped_column(SmallInteger)
    end_minute: Mapped[int] = mapped_column(SmallInteger)
    subject_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))
    teacher_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))
    label: Mapped[str | None] = mapped_column(String(60))
    room: Mapped[str | None] = mapped_column(String(40))
    parallel: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    meeting_url: Mapped[str | None] = mapped_column(String(500))

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "term_id"],
            ["academic_terms.tenant_id", "academic_terms.id"],
            name="fk_timetable_periods_term",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "class_id"],
            ["academic_classes.tenant_id", "academic_classes.id"],
            name="fk_timetable_periods_class",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "subject_id"],
            ["academic_subjects.tenant_id", "academic_subjects.id"],
            name="fk_timetable_periods_subject",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "teacher_id"],
            ["school_users.tenant_id", "school_users.id"],
            name="fk_timetable_periods_teacher",
            ondelete="SET NULL (teacher_id)",
        ),
        CheckConstraint("day BETWEEN 1 AND 7", name="day_range"),
        CheckConstraint("NOT parallel OR subject_id IS NOT NULL", name="parallel_needs_subject"),
        CheckConstraint(
            "meeting_url IS NULL OR meeting_url LIKE 'https://%'", name="meeting_url_https"
        ),
        CheckConstraint(
            "start_minute >= 0 AND end_minute <= 1440 AND end_minute > start_minute",
            name="time_order",
        ),
        CheckConstraint("subject_id IS NOT NULL OR label IS NOT NULL", name="subject_or_label"),
        Index("ix_timetable_periods_class", "tenant_id", "term_id", "class_id"),
        Index("ix_timetable_periods_teacher", "tenant_id", "term_id", "teacher_id"),
    )


class CalendarEventRow(Base):
    __tablename__ = "calendar_events"

    tenant_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    title: Mapped[str] = mapped_column(String(120))
    description: Mapped[str | None] = mapped_column(Text)
    category: Mapped[str] = mapped_column(String(16))
    starts_on: Mapped[date] = mapped_column(Date)
    ends_on: Mapped[date] = mapped_column(Date)
    start_minute: Mapped[int | None] = mapped_column(SmallInteger)
    end_minute: Mapped[int | None] = mapped_column(SmallInteger)
    levels: Mapped[list[str]] = mapped_column(ARRAY(String(16)), server_default=text("'{}'"))
    created_by: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    cancelled: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "created_by"],
            ["school_users.tenant_id", "school_users.id"],
            name="fk_calendar_events_author",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "category IN ('holiday', 'break', 'exam', 'event', 'meeting', 'closure', 'other')",
            name="category_known",
        ),
        CheckConstraint("ends_on >= starts_on", name="date_order"),
        CheckConstraint("(start_minute IS NULL) = (end_minute IS NULL)", name="both_times_or_none"),
        Index("ix_calendar_events_dates", "tenant_id", "starts_on", "ends_on"),
    )


class LessonNoteRow(Base):
    __tablename__ = "lesson_notes"

    tenant_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    class_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    subject_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    term_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    week: Mapped[int] = mapped_column(SmallInteger)
    topic: Mapped[str] = mapped_column(String(200))
    objectives: Mapped[str | None] = mapped_column(Text)
    content: Mapped[str] = mapped_column(Text)
    resources: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(12))
    author_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reviewed_by: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review_comment: Mapped[str | None] = mapped_column(Text)
    version: Mapped[int] = mapped_column(Integer, server_default=text("1"))

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "class_id"],
            ["academic_classes.tenant_id", "academic_classes.id"],
            name="fk_lesson_notes_class",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "subject_id"],
            ["academic_subjects.tenant_id", "academic_subjects.id"],
            name="fk_lesson_notes_subject",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "term_id"],
            ["academic_terms.tenant_id", "academic_terms.id"],
            name="fk_lesson_notes_term",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "author_id"],
            ["school_users.tenant_id", "school_users.id"],
            name="fk_lesson_notes_author",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "tenant_id", "class_id", "subject_id", "term_id", "week", name="uq_lesson_notes_week"
        ),
        CheckConstraint("week BETWEEN 1 AND 20", name="week_range"),
        CheckConstraint(
            "status IN ('draft', 'submitted', 'approved', 'returned')", name="status_known"
        ),
        CheckConstraint(
            "reviewed_by IS NULL OR reviewed_by <> author_id", name="reviewed_by_someone_else"
        ),
        Index("ix_lesson_notes_term_status", "tenant_id", "term_id", "status"),
    )
