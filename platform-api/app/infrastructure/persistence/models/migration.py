"""Records of schools moved from the old system: which old id became which new one."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKeyConstraint, String
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.persistence.sqlalchemy.base import Base


class LegacyIdRow(Base):
    """One old record and the new record it became, so an import can be re-run safely."""

    __tablename__ = "legacy_id_map"

    tenant_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    kind: Mapped[str] = mapped_column(String(24), primary_key=True)
    legacy_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    new_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True))
    imported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),)
