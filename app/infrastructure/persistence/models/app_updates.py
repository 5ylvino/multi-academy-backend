"""Over-the-air updates for the mobile app. Platform-level tables (no school)."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, DateTime, Index, String, Text
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.persistence.sqlalchemy.base import Base


class AppUpdateRow(Base):
    __tablename__ = "app_updates"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    runtime_version: Mapped[str] = mapped_column(String(64))
    platform: Mapped[str] = mapped_column(String(8))
    kind: Mapped[str] = mapped_column(String(8))
    body: Mapped[str] = mapped_column(Text)
    signature: Mapped[str] = mapped_column(Text)
    message: Mapped[str] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("platform IN ('ios', 'android')", name="platform_known"),
        CheckConstraint("kind IN ('update', 'rollback')", name="kind_known"),
        Index("ix_app_updates_latest", "runtime_version", "platform", "created_at"),
    )


class AppUpdateAssetRow(Base):
    __tablename__ = "app_update_assets"

    hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    content_type: Mapped[str] = mapped_column(String(100))
    size: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (CheckConstraint("size >= 0", name="size_positive"),)
