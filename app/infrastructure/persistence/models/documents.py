"""Printable documents and the school letterhead. Tenant-scoped (RLS)."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    SmallInteger,
    String,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.persistence.sqlalchemy.base import Base


class DocumentRow(Base):
    __tablename__ = "documents"

    tenant_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    kind: Mapped[str] = mapped_column(String(32))
    subject_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    reference: Mapped[str] = mapped_column(String(80))
    requested_by: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    fingerprint: Mapped[str] = mapped_column(String(64))
    content: Mapped[dict[str, Any]] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(16))
    attempts: Mapped[int] = mapped_column(SmallInteger, server_default=text("0"))
    file_key: Mapped[str | None] = mapped_column(String(300))
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    sha256: Mapped[str | None] = mapped_column(String(64))
    failure: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ready_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "requested_by"],
            ["school_users.tenant_id", "school_users.id"],
            name="fk_documents_requested_by_school_users",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "subject_id"],
            ["school_users.tenant_id", "school_users.id"],
            name="fk_documents_subject_id_school_users",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "kind IN ('report_card', 'fee_statement', 'payment_receipt')", name="kind_known"
        ),
        CheckConstraint("status IN ('pending', 'ready', 'failed')", name="status_known"),
        CheckConstraint(
            "status <> 'ready' OR (file_key IS NOT NULL AND sha256 IS NOT NULL)",
            name="ready_has_file",
        ),
        Index("ix_documents_reuse", "tenant_id", "requested_by", "fingerprint"),
        Index("ix_documents_expires_at", "expires_at"),
    )


class LetterheadRow(Base):
    __tablename__ = "school_letterheads"

    tenant_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    address: Mapped[str | None] = mapped_column(String(300))
    phone: Mapped[str | None] = mapped_column(String(60))
    email: Mapped[str | None] = mapped_column(String(254))
    website: Mapped[str | None] = mapped_column(String(200))
    motto: Mapped[str | None] = mapped_column(String(160))
    crest_key: Mapped[str | None] = mapped_column(String(300))
    crest_type: Mapped[str | None] = mapped_column(String(32))
    crest_sha256: Mapped[str | None] = mapped_column(String(64))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_by: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))

    __table_args__ = (ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),)
