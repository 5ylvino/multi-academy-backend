"""Academics tables. All tenant-scoped with RLS; ``tenant_id`` leads every key."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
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
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.persistence.sqlalchemy.base import Base


class AcademicSessionRow(Base):
    __tablename__ = "academic_sessions"

    tenant_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    name: Mapped[str] = mapped_column(String(64))
    starts_on: Mapped[date] = mapped_column(Date)
    ends_on: Mapped[date] = mapped_column(Date)
    is_current: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        Index(
            "uq_academic_sessions_current",
            "tenant_id",
            unique=True,
            postgresql_where=text("is_current"),
        ),
    )


class TermRow(Base):
    __tablename__ = "academic_terms"

    tenant_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    session_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    number: Mapped[int] = mapped_column(SmallInteger)
    name: Mapped[str] = mapped_column(String(64))
    starts_on: Mapped[date] = mapped_column(Date)
    ends_on: Mapped[date] = mapped_column(Date)
    is_current: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "session_id"],
            ["academic_sessions.tenant_id", "academic_sessions.id"],
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "tenant_id",
            "session_id",
            "number",
            name="uq_academic_terms_session_number",
            deferrable=True,
            initially="DEFERRED",
        ),
        CheckConstraint("number BETWEEN 1 AND 6", name="term_number_range"),
        Index(
            "uq_academic_terms_current",
            "tenant_id",
            unique=True,
            postgresql_where=text("is_current"),
        ),
    )


class SchoolClassRow(Base):
    __tablename__ = "academic_classes"

    tenant_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    code: Mapped[str] = mapped_column(String(32))
    grade_level: Mapped[str] = mapped_column(String(16))
    class_teacher_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))
    capacity: Mapped[int | None] = mapped_column(Integer)
    active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))

    __table_args__ = (
        ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        ForeignKeyConstraint(
            ["tenant_id", "grade_level"],
            ["grade_levels.tenant_id", "grade_levels.code"],
            ondelete="RESTRICT",
            name="fk_academic_classes_grade_level_grade_levels",
        ),
        Index("uq_academic_classes_code", "tenant_id", "code", unique=True),
    )


class SubjectRow(Base):
    __tablename__ = "academic_subjects"

    tenant_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    code: Mapped[str] = mapped_column(String(32))
    grade_level: Mapped[str] = mapped_column(String(16))
    description: Mapped[str] = mapped_column(Text, server_default=text("''"))
    elective: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))

    __table_args__ = (
        ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        ForeignKeyConstraint(
            ["tenant_id", "grade_level"],
            ["grade_levels.tenant_id", "grade_levels.code"],
            ondelete="RESTRICT",
            name="fk_academic_subjects_grade_level_grade_levels",
        ),
        Index("uq_academic_subjects_code_level", "tenant_id", "grade_level", "code", unique=True),
    )


class ClassSubjectRow(Base):
    __tablename__ = "academic_class_subjects"

    tenant_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    class_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    subject_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    teacher_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "class_id"],
            ["academic_classes.tenant_id", "academic_classes.id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "subject_id"],
            ["academic_subjects.tenant_id", "academic_subjects.id"],
            ondelete="CASCADE",
        ),
        Index("ix_academic_class_subjects_subject", "tenant_id", "subject_id"),
    )


class EnrolmentRow(Base):
    __tablename__ = "academic_enrolments"

    tenant_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    student_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    class_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    session_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    status: Mapped[str] = mapped_column(String(16))
    enrolled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "student_id"],
            ["school_users.tenant_id", "school_users.id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "class_id"],
            ["academic_classes.tenant_id", "academic_classes.id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "session_id"],
            ["academic_sessions.tenant_id", "academic_sessions.id"],
            ondelete="CASCADE",
        ),
        Index(
            "uq_academic_enrolments_active",
            "tenant_id",
            "student_id",
            "session_id",
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
        Index("ix_academic_enrolments_roster", "tenant_id", "class_id", "session_id", "status"),
    )


class CombinationRow(Base):
    """A named set of subject codes, such as Science: PHY, CHE, BIO, FMA."""

    __tablename__ = "academic_combinations"

    tenant_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    name: Mapped[str] = mapped_column(String(60))
    description: Mapped[str] = mapped_column(String(500), server_default=text("''"))
    subject_codes: Mapped[list[str]] = mapped_column(ARRAY(String(32)))
    active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        CheckConstraint("cardinality(subject_codes) BETWEEN 1 AND 15", name="subject_codes_count"),
        Index(
            "uq_academic_combinations_name",
            "tenant_id",
            text("lower(name)"),
            unique=True,
        ),
    )


class StudentCombinationRow(Base):
    """The combination a student follows in a session."""

    __tablename__ = "academic_student_combinations"

    tenant_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    session_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    student_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    combination_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "session_id"],
            ["academic_sessions.tenant_id", "academic_sessions.id"],
            ondelete="CASCADE",
            name="fk_academic_student_combinations_session",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "student_id"],
            ["school_users.tenant_id", "school_users.id"],
            ondelete="CASCADE",
            name="fk_academic_student_combinations_student",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "combination_id"],
            ["academic_combinations.tenant_id", "academic_combinations.id"],
            ondelete="RESTRICT",
            name="fk_academic_student_combinations_combination",
        ),
    )


class SubjectChoiceRow(Base):
    """An elective a student takes in a session."""

    __tablename__ = "academic_subject_choices"

    tenant_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    session_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    student_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    subject_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "session_id"],
            ["academic_sessions.tenant_id", "academic_sessions.id"],
            ondelete="CASCADE",
            name="fk_academic_subject_choices_session",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "student_id"],
            ["school_users.tenant_id", "school_users.id"],
            ondelete="CASCADE",
            name="fk_academic_subject_choices_student",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "subject_id"],
            ["academic_subjects.tenant_id", "academic_subjects.id"],
            ondelete="CASCADE",
            name="fk_academic_subject_choices_subject",
        ),
        Index("ix_academic_subject_choices_subject", "tenant_id", "session_id", "subject_id"),
    )


class SectionRow(Base):
    """A group of levels under its own academic heads (e.g. "Nursery and Primary")."""

    __tablename__ = "academic_sections"

    tenant_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    name: Mapped[str] = mapped_column(String(60))
    code: Mapped[str] = mapped_column(String(40))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        Index("uq_academic_sections_code", "tenant_id", "code", unique=True),
    )


class GradeLevelRow(Base):
    """One of the school's ordered levels (Nursery 1, Primary 4, JSS 2, ...), in one section."""

    __tablename__ = "grade_levels"

    tenant_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    code: Mapped[str] = mapped_column(String(16), primary_key=True)
    name: Mapped[str] = mapped_column(String(60))
    ordinal: Mapped[int] = mapped_column(SmallInteger)
    stage: Mapped[str] = mapped_column(String(16))
    section_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        ForeignKeyConstraint(
            ["tenant_id", "section_id"],
            ["academic_sections.tenant_id", "academic_sections.id"],
            ondelete="RESTRICT",
            name="fk_grade_levels_section",
        ),
        UniqueConstraint(
            "tenant_id",
            "ordinal",
            name="uq_grade_levels_ordinal",
            deferrable=True,
            initially="DEFERRED",
        ),
        CheckConstraint(
            "stage IN ('early_childhood', 'primary', 'lower_secondary', 'upper_secondary')",
            name="stage_known",
        ),
        CheckConstraint("ordinal BETWEEN 1 AND 99", name="ordinal_range"),
        CheckConstraint("code ~ '^[a-z0-9][a-z0-9_-]{0,15}$'", name="code_format"),
        Index("ix_grade_levels_section", "tenant_id", "section_id"),
    )


class SectionStaffRow(Base):
    """A head, teacher or other staff member working in a section."""

    __tablename__ = "academic_section_staff"

    tenant_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    section_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    assigned_by: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))
    assigned_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "section_id"],
            ["academic_sections.tenant_id", "academic_sections.id"],
            ondelete="RESTRICT",
            name="fk_academic_section_staff_section",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["school_users.tenant_id", "school_users.id"],
            ondelete="CASCADE",
            name="fk_academic_section_staff_user",
        ),
        Index("ix_academic_section_staff_user", "tenant_id", "user_id"),
    )


class SectionRoleRow(Base):
    """A service role (bursar, nurse, ...) that this school runs per section rather than for
    the whole school. The owner chooses at sign-up."""

    __tablename__ = "academic_section_roles"

    tenant_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    role: Mapped[str] = mapped_column(String(40), primary_key=True)

    __table_args__ = (
        ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        CheckConstraint(
            "role IN ('bursar', 'nurse', 'guard', 'driver', 'administrative_staff')",
            name="role_known",
        ),
    )


class SectionFeatureRow(Base):
    """A feature switched on for a section. Sections run different activities, so each has
    its own set (boarding, for example, is usually only in secondary)."""

    __tablename__ = "academic_section_features"

    tenant_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    section_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    feature: Mapped[str] = mapped_column(String(32), primary_key=True)

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "section_id"],
            ["academic_sections.tenant_id", "academic_sections.id"],
            ondelete="CASCADE",
            name="fk_academic_section_features_section",
        ),
    )


class PromotionRow(Base):
    """One end-of-session decision per student per session (promote, repeat, graduate, leave)."""

    __tablename__ = "academic_promotions"

    tenant_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    student_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    from_session_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    from_class_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    outcome: Mapped[str] = mapped_column(String(12))
    to_session_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    to_class_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))
    enrolment_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))
    average: Mapped[Decimal | None] = mapped_column(Numeric(6, 2))
    note: Mapped[str | None] = mapped_column(String(300))
    decided_by: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    version: Mapped[int] = mapped_column(Integer, server_default=text("1"))

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "student_id"],
            ["school_users.tenant_id", "school_users.id"],
            name="fk_academic_promotions_student",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "from_session_id"],
            ["academic_sessions.tenant_id", "academic_sessions.id"],
            name="fk_academic_promotions_from_session",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "to_session_id"],
            ["academic_sessions.tenant_id", "academic_sessions.id"],
            name="fk_academic_promotions_to_session",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "from_class_id"],
            ["academic_classes.tenant_id", "academic_classes.id"],
            name="fk_academic_promotions_from_class",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "to_class_id"],
            ["academic_classes.tenant_id", "academic_classes.id"],
            name="fk_academic_promotions_to_class",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "enrolment_id"],
            ["academic_enrolments.tenant_id", "academic_enrolments.id"],
            name="fk_academic_promotions_enrolment",
            ondelete="SET NULL (enrolment_id)",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "decided_by"],
            ["school_users.tenant_id", "school_users.id"],
            name="fk_academic_promotions_decided_by",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "tenant_id", "student_id", "from_session_id", name="uq_academic_promotions_student"
        ),
        CheckConstraint(
            "outcome IN ('promote', 'repeat', 'graduate', 'leave')", name="outcome_known"
        ),
        CheckConstraint(
            "(outcome IN ('promote', 'repeat')) = (to_class_id IS NOT NULL)",
            name="class_only_when_enrolling",
        ),
        CheckConstraint("to_session_id <> from_session_id", name="next_session"),
        Index("ix_academic_promotions_class", "tenant_id", "from_session_id", "from_class_id"),
    )
