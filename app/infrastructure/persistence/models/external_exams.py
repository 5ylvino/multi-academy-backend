"""External examinations (WAEC, NECO, NABTEB, JAMB, BECE): bodies, sittings, entries, results.
Tenant-scoped."""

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
    SmallInteger,
    String,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.persistence.sqlalchemy.base import Base

_USER = ["school_users.tenant_id", "school_users.id"]


class ExamBodyRow(Base):
    __tablename__ = "external_exam_bodies"

    tenant_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    code: Mapped[str] = mapped_column(String(16))
    name: Mapped[str] = mapped_column(String(120))
    active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))

    __table_args__ = (
        ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        Index("uq_external_exam_bodies_code", "tenant_id", "code", unique=True),
    )


class ExternalExamRow(Base):
    __tablename__ = "external_exams"

    tenant_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    body_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    name: Mapped[str] = mapped_column(String(120))
    year: Mapped[int] = mapped_column(SmallInteger)
    grading: Mapped[str] = mapped_column(String(12))
    grade_levels: Mapped[list[str]] = mapped_column(ARRAY(String(16)))
    min_subjects: Mapped[int] = mapped_column(SmallInteger)
    max_subjects: Mapped[int] = mapped_column(SmallInteger)
    required_codes: Mapped[list[str]] = mapped_column(ARRAY(String(16)))
    credits_needed: Mapped[int] = mapped_column(SmallInteger)
    register_by: Mapped[date | None] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(8))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "body_id"],
            ["external_exam_bodies.tenant_id", "external_exam_bodies.id"],
            name="fk_external_exams_body",
        ),
        CheckConstraint("grading IN ('nine_point', 'bece', 'score_100')", name="grading_known"),
        CheckConstraint("status IN ('open', 'closed')", name="status_known"),
        CheckConstraint("year BETWEEN 2000 AND 2100", name="year_range"),
        CheckConstraint(
            "min_subjects BETWEEN 1 AND max_subjects AND max_subjects <= 12", name="subjects_range"
        ),
        CheckConstraint("credits_needed BETWEEN 0 AND max_subjects", name="credits_range"),
        Index("ix_external_exams_year", "tenant_id", "year"),
    )


class ExamEntryRow(Base):
    __tablename__ = "external_exam_entries"

    tenant_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    exam_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    student_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    subject_ids: Mapped[list[UUID]] = mapped_column(ARRAY(PgUUID(as_uuid=True)))
    candidate_number: Mapped[str | None] = mapped_column(String(24))
    status: Mapped[str] = mapped_column(String(10))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "exam_id"],
            ["external_exams.tenant_id", "external_exams.id"],
            name="fk_external_exam_entries_exam",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "student_id"],
            _USER,
            name="fk_external_exam_entries_student",
            ondelete="CASCADE",
        ),
        CheckConstraint("status IN ('entered', 'withdrawn')", name="status_known"),
        CheckConstraint("cardinality(subject_ids) BETWEEN 1 AND 12", name="subject_count_range"),
        Index(
            "uq_external_exam_entries_student", "tenant_id", "exam_id", "student_id", unique=True
        ),
        Index(
            "uq_external_exam_entries_candidate",
            "tenant_id",
            "exam_id",
            "candidate_number",
            unique=True,
            postgresql_where=text("candidate_number IS NOT NULL"),
        ),
        Index("ix_external_exam_entries_student", "tenant_id", "student_id"),
    )


class ExamResultRow(Base):
    __tablename__ = "external_exam_results"

    tenant_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    entry_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    subject_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    grade: Mapped[str] = mapped_column(String(4))
    recorded_by: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "entry_id"],
            ["external_exam_entries.tenant_id", "external_exam_entries.id"],
            name="fk_external_exam_results_entry",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "subject_id"],
            ["academic_subjects.tenant_id", "academic_subjects.id"],
            name="fk_external_exam_results_subject",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "recorded_by"], _USER, name="fk_external_exam_results_recorded_by"
        ),
    )


__all__ = ["ExamBodyRow", "ExamEntryRow", "ExamResultRow", "ExternalExamRow"]
