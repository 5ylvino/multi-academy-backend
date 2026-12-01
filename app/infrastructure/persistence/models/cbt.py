"""Computer-based tests: question bank, exams, frozen exam items and attempts. Tenant-scoped."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.persistence.sqlalchemy.base import Base


class CbtQuestionRow(Base):
    __tablename__ = "cbt_questions"

    tenant_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    subject_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    grade_level: Mapped[str] = mapped_column(String(16))
    topic: Mapped[str | None] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(24))
    prompt: Mapped[str] = mapped_column(Text)
    options: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    answer: Mapped[list[str]] = mapped_column(JSONB)
    explanation: Mapped[str | None] = mapped_column(Text)
    points: Mapped[Decimal] = mapped_column(Numeric(6, 2))
    difficulty: Mapped[str] = mapped_column(String(8))
    status: Mapped[str] = mapped_column(String(12))
    created_by: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    version: Mapped[int] = mapped_column(Integer, server_default=text("1"))

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "subject_id"],
            ["academic_subjects.tenant_id", "academic_subjects.id"],
            name="fk_cbt_questions_subject",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "created_by"],
            ["school_users.tenant_id", "school_users.id"],
            name="fk_cbt_questions_author",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "kind IN ('single_choice', 'multiple_choice', 'true_false', 'numeric', 'short_text')",
            name="kind_known",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "grade_level"],
            ["grade_levels.tenant_id", "grade_levels.code"],
            ondelete="RESTRICT",
            name="fk_cbt_questions_grade_level_grade_levels",
        ),
        CheckConstraint("difficulty IN ('easy', 'medium', 'hard')", name="difficulty_known"),
        CheckConstraint("status IN ('active', 'retired')", name="status_known"),
        CheckConstraint("points > 0 AND points <= 100", name="points_range"),
        Index("ix_cbt_questions_bank", "tenant_id", "subject_id", "grade_level", "status"),
    )


class CbtExamRow(Base):
    __tablename__ = "cbt_exams"

    tenant_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    title: Mapped[str] = mapped_column(String(160))
    instructions: Mapped[str | None] = mapped_column(Text)
    subject_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    grade_level: Mapped[str] = mapped_column(String(16))
    class_ids: Mapped[list[UUID]] = mapped_column(ARRAY(PgUUID(as_uuid=True)))
    term_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))
    kind: Mapped[str] = mapped_column(String(12))
    duration_minutes: Mapped[int] = mapped_column(SmallInteger)
    opens_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    closes_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    max_attempts: Mapped[int] = mapped_column(SmallInteger)
    shuffle_questions: Mapped[bool] = mapped_column(Boolean)
    shuffle_options: Mapped[bool] = mapped_column(Boolean)
    results_policy: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(12))
    created_by: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    published_by: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    results_released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    version: Mapped[int] = mapped_column(Integer, server_default=text("1"))

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "subject_id"],
            ["academic_subjects.tenant_id", "academic_subjects.id"],
            name="fk_cbt_exams_subject",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "term_id"],
            ["academic_terms.tenant_id", "academic_terms.id"],
            name="fk_cbt_exams_term",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "created_by"],
            ["school_users.tenant_id", "school_users.id"],
            name="fk_cbt_exams_author",
            ondelete="RESTRICT",
        ),
        CheckConstraint("kind IN ('practice', 'test', 'exam')", name="kind_known"),
        CheckConstraint(
            "results_policy IN ('after_submit', 'after_close', 'on_release')", name="policy_known"
        ),
        CheckConstraint("status IN ('draft', 'published', 'cancelled')", name="status_known"),
        ForeignKeyConstraint(
            ["tenant_id", "grade_level"],
            ["grade_levels.tenant_id", "grade_levels.code"],
            ondelete="RESTRICT",
            name="fk_cbt_exams_grade_level_grade_levels",
        ),
        CheckConstraint("cardinality(class_ids) > 0", name="has_classes"),
        CheckConstraint("closes_at > opens_at", name="window_order"),
        CheckConstraint("duration_minutes BETWEEN 1 AND 360", name="duration_range"),
        CheckConstraint("max_attempts BETWEEN 1 AND 10", name="attempts_range"),
        CheckConstraint(
            "status <> 'published' OR (published_by IS NOT NULL AND published_at IS NOT NULL)",
            name="published_by_someone",
        ),
        Index("ix_cbt_exams_subject", "tenant_id", "subject_id"),
        Index("ix_cbt_exams_classes", "class_ids", postgresql_using="gin"),
    )


class CbtExamItemRow(Base):
    __tablename__ = "cbt_exam_items"

    tenant_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    exam_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    position: Mapped[int] = mapped_column(SmallInteger)
    question_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    points: Mapped[Decimal] = mapped_column(Numeric(6, 2))
    content: Mapped[dict[str, Any] | None] = mapped_column(JSONB)

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "exam_id"],
            ["cbt_exams.tenant_id", "cbt_exams.id"],
            name="fk_cbt_exam_items_exam",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "question_id"],
            ["cbt_questions.tenant_id", "cbt_questions.id"],
            name="fk_cbt_exam_items_question",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("tenant_id", "exam_id", "question_id", name="uq_cbt_exam_items_question"),
        CheckConstraint("points > 0 AND points <= 100", name="points_range"),
    )


class CbtAttemptRow(Base):
    __tablename__ = "cbt_attempts"

    tenant_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    exam_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    student_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    attempt_no: Mapped[int] = mapped_column(SmallInteger)
    status: Mapped[str] = mapped_column(String(12))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    deadline_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    item_order: Mapped[list[UUID]] = mapped_column(ARRAY(PgUUID(as_uuid=True)))
    option_orders: Mapped[dict[str, list[str]]] = mapped_column(JSONB)
    answers: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    marks: Mapped[dict[str, str]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    score: Mapped[Decimal | None] = mapped_column(Numeric(8, 2))
    max_score: Mapped[Decimal | None] = mapped_column(Numeric(8, 2))
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    auto_submitted: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    version: Mapped[int] = mapped_column(Integer, server_default=text("1"))

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "exam_id"],
            ["cbt_exams.tenant_id", "cbt_exams.id"],
            name="fk_cbt_attempts_exam",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "student_id"],
            ["school_users.tenant_id", "school_users.id"],
            name="fk_cbt_attempts_student",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "tenant_id", "exam_id", "student_id", "attempt_no", name="uq_cbt_attempts_number"
        ),
        CheckConstraint("status IN ('in_progress', 'submitted')", name="status_known"),
        CheckConstraint(
            "status <> 'submitted' OR (score IS NOT NULL AND submitted_at IS NOT NULL)",
            name="submitted_is_marked",
        ),
        Index(
            "uq_cbt_attempts_one_open",
            "tenant_id",
            "exam_id",
            "student_id",
            unique=True,
            postgresql_where=text("status = 'in_progress'"),
        ),
        Index(
            "ix_cbt_attempts_open_deadline",
            "deadline_at",
            postgresql_where=text("status = 'in_progress'"),
        ),
        Index("ix_cbt_attempts_student", "tenant_id", "student_id"),
    )
