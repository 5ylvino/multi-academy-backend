"""Consent to optional processing of a child's data, and retention settings. Tenant-scoped."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.persistence.sqlalchemy.base import Base

_USER = ["school_users.tenant_id", "school_users.id"]


class DataConsentRow(Base):
    """A consent given and perhaps withdrawn. Kept as history; never deleted by the app."""

    __tablename__ = "privacy_consents"

    tenant_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    student_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    purpose: Mapped[str] = mapped_column(String(24))
    method: Mapped[str] = mapped_column(String(8))
    given_by: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    note: Mapped[str | None] = mapped_column(String(280))
    given_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    withdrawn_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    withdrawn_by: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "student_id"],
            _USER,
            name="fk_privacy_consents_student",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(["tenant_id", "given_by"], _USER, name="fk_privacy_consents_given_by"),
        ForeignKeyConstraint(
            ["tenant_id", "withdrawn_by"], _USER, name="fk_privacy_consents_withdrawn_by"
        ),
        CheckConstraint("purpose IN ('ai_tutor')", name="purpose_known"),
        CheckConstraint("method IN ('in_app', 'paper')", name="method_known"),
        CheckConstraint("method = 'in_app' OR note IS NOT NULL", name="paper_has_note"),
        CheckConstraint(
            "(withdrawn_at IS NULL) = (withdrawn_by IS NULL)", name="withdrawal_complete"
        ),
        Index(
            "uq_privacy_consents_active",
            "tenant_id",
            "student_id",
            "purpose",
            unique=True,
            postgresql_where=text("withdrawn_at IS NULL"),
        ),
        Index("ix_privacy_consents_student", "tenant_id", "student_id", "given_at"),
    )


class RetentionSettingsRow(Base):
    """How long a school keeps records that have served their purpose. No row: defaults."""

    __tablename__ = "privacy_retention_settings"

    tenant_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    tutor_conversation_days: Mapped[int] = mapped_column(Integer)
    read_notification_days: Mapped[int] = mapped_column(Integer)

    __table_args__ = (
        ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        CheckConstraint(
            "tutor_conversation_days BETWEEN 30 AND 2555", name="tutor_conversation_days_range"
        ),
        CheckConstraint(
            "read_notification_days BETWEEN 30 AND 730", name="read_notification_days_range"
        ),
    )
