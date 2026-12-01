"""Consent slips and each student's reply. Tenant-scoped."""

from __future__ import annotations

from datetime import date, datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.persistence.sqlalchemy.base import Base


class ConsentSlipRow(Base):
    __tablename__ = "consent_slips"

    tenant_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    title: Mapped[str] = mapped_column(String(150))
    details: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(String(12))
    grade_level: Mapped[str] = mapped_column(String(16))
    class_ids: Mapped[list[UUID]] = mapped_column(ARRAY(PgUUID(as_uuid=True)))
    event_on: Mapped[date | None] = mapped_column(Date)
    respond_by: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(12))
    created_by: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reminded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    version: Mapped[int] = mapped_column(Integer, server_default=text("1"))

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "created_by"],
            ["school_users.tenant_id", "school_users.id"],
            name="fk_consent_slips_author",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "kind IN ('trip', 'event', 'medical', 'media', 'other')", name="kind_known"
        ),
        CheckConstraint("status IN ('draft', 'open', 'closed', 'cancelled')", name="status_known"),
        ForeignKeyConstraint(
            ["tenant_id", "grade_level"],
            ["grade_levels.tenant_id", "grade_levels.code"],
            ondelete="RESTRICT",
            name="fk_consent_slips_grade_level_grade_levels",
        ),
        CheckConstraint("cardinality(class_ids) BETWEEN 1 AND 30", name="class_count"),
        CheckConstraint(
            "status IN ('draft', 'cancelled') OR sent_at IS NOT NULL",
            name="sent_when_open_or_closed",
        ),
        Index("ix_consent_slips_status", "tenant_id", "status", "respond_by"),
    )


class ConsentReplyRow(Base):
    __tablename__ = "consent_replies"

    tenant_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    slip_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    student_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    class_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    answer: Mapped[str] = mapped_column(String(10), server_default=text("'pending'"))
    answered_by: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))
    answered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    note: Mapped[str | None] = mapped_column(String(500))
    changes: Mapped[int] = mapped_column(SmallInteger, server_default=text("0"))

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "slip_id"],
            ["consent_slips.tenant_id", "consent_slips.id"],
            name="fk_consent_replies_slip",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "student_id"],
            ["school_users.tenant_id", "school_users.id"],
            name="fk_consent_replies_student",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "answered_by"],
            ["school_users.tenant_id", "school_users.id"],
            name="fk_consent_replies_answered_by",
            ondelete="RESTRICT",
        ),
        CheckConstraint("answer IN ('pending', 'given', 'declined')", name="answer_known"),
        CheckConstraint(
            "(answer = 'pending') = (answered_at IS NULL)", name="answered_when_not_pending"
        ),
        Index("ix_consent_replies_student", "tenant_id", "student_id"),
    )
