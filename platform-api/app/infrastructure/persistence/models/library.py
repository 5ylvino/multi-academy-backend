"""The school library: lending rules, the catalogue, copies and loans. Tenant-scoped."""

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
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.persistence.sqlalchemy.base import Base


class LibrarySettingsRow(Base):
    """One row per school: lending rules and the counter behind automatic accession codes."""

    __tablename__ = "library_settings"

    tenant_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    loan_days: Mapped[int] = mapped_column(SmallInteger, server_default=text("14"))
    student_limit: Mapped[int] = mapped_column(SmallInteger, server_default=text("3"))
    staff_limit: Mapped[int] = mapped_column(SmallInteger, server_default=text("5"))
    next_accession: Mapped[int] = mapped_column(Integer, server_default=text("1"))

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name="fk_library_settings_tenant", ondelete="CASCADE"
        ),
        CheckConstraint("loan_days BETWEEN 1 AND 90", name="loan_days_range"),
        CheckConstraint(
            "student_limit BETWEEN 1 AND 20 AND staff_limit BETWEEN 1 AND 20", name="limits_range"
        ),
        CheckConstraint("next_accession >= 1", name="counter_positive"),
    )


class LibraryBookRow(Base):
    __tablename__ = "library_books"

    tenant_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    title: Mapped[str] = mapped_column(String(300))
    authors: Mapped[str | None] = mapped_column(String(300))
    isbn: Mapped[str | None] = mapped_column(String(13))
    publisher: Mapped[str | None] = mapped_column(String(200))
    year: Mapped[int | None] = mapped_column(SmallInteger)
    category: Mapped[str | None] = mapped_column(String(60))
    grade_level: Mapped[str | None] = mapped_column(String(16))
    shelf: Mapped[str | None] = mapped_column(String(40))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "grade_level"],
            ["grade_levels.tenant_id", "grade_levels.code"],
            ondelete="RESTRICT",
            name="fk_library_books_grade_level_grade_levels",
        ),
        Index("ix_library_books_title", "tenant_id", text("lower(title)")),
        Index("ix_library_books_isbn", "tenant_id", "isbn"),
    )


class LibraryCopyRow(Base):
    __tablename__ = "library_copies"

    tenant_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    book_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    accession: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(12))
    note: Mapped[str | None] = mapped_column(String(300))
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "book_id"],
            ["library_books.tenant_id", "library_books.id"],
            name="fk_library_copies_book",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("tenant_id", "accession", name="uq_library_copies_accession"),
        CheckConstraint(
            "status IN ('available', 'on_loan', 'lost', 'withdrawn')", name="status_known"
        ),
        Index("ix_library_copies_book", "tenant_id", "book_id"),
    )


class LibraryLoanRow(Base):
    __tablename__ = "library_loans"

    tenant_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    copy_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    book_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    borrower_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    issued_by: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    due_on: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(10))
    renewals: Mapped[int] = mapped_column(SmallInteger, server_default=text("0"))
    returned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_by: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))
    reminded_on: Mapped[date | None] = mapped_column(Date)

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "copy_id"],
            ["library_copies.tenant_id", "library_copies.id"],
            name="fk_library_loans_copy",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "book_id"],
            ["library_books.tenant_id", "library_books.id"],
            name="fk_library_loans_book",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "borrower_id"],
            ["school_users.tenant_id", "school_users.id"],
            name="fk_library_loans_borrower",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "issued_by"],
            ["school_users.tenant_id", "school_users.id"],
            name="fk_library_loans_issuer",
            ondelete="RESTRICT",
        ),
        CheckConstraint("status IN ('open', 'returned', 'lost')", name="status_known"),
        CheckConstraint("renewals BETWEEN 0 AND 2", name="renewals_range"),
        CheckConstraint("(status = 'open') = (returned_at IS NULL)", name="closed_when_returned"),
        # A copy is out on at most one loan at a time.
        Index(
            "uq_library_loans_open_copy",
            "tenant_id",
            "copy_id",
            unique=True,
            postgresql_where=text("status = 'open'"),
        ),
        Index("ix_library_loans_borrower", "tenant_id", "borrower_id", "status"),
        Index(
            "ix_library_loans_open_due",
            "due_on",
            postgresql_where=text("status = 'open'"),
        ),
    )
