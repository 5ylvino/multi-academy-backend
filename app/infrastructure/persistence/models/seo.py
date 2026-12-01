"""The public website's search and social metadata. Platform-level: no school owns these rows.

Anyone may read them (they end up in public HTML); only platform scope may change them.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Integer,
    SmallInteger,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.persistence.sqlalchemy.base import Base


class SeoSiteRow(Base):
    """Exactly one row (``id = 1``)."""

    __tablename__ = "seo_site_settings"

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    site_name: Mapped[str] = mapped_column(String(120))
    short_name: Mapped[str] = mapped_column(String(40))
    tagline: Mapped[str] = mapped_column(String(160), server_default=text("''"))
    default_description: Mapped[str] = mapped_column(String(320))
    default_keywords: Mapped[list[str]] = mapped_column(JSONB, server_default=text("'[]'"))
    locale: Mapped[str] = mapped_column(String(5), server_default=text("'en_NG'"))
    twitter_site: Mapped[str] = mapped_column(String(16), server_default=text("''"))
    default_og_image_url: Mapped[str] = mapped_column(String(500), server_default=text("''"))
    default_og_image_alt: Mapped[str] = mapped_column(String(200), server_default=text("''"))
    organization: Mapped[dict[str, Any]] = mapped_column(JSONB)
    application_category: Mapped[str] = mapped_column(String(64))
    operating_system: Mapped[str] = mapped_column(String(60))
    indexing_enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    robots_rules: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default=text("'[]'"))
    google_site_verification: Mapped[str] = mapped_column(String(100), server_default=text("''"))
    bing_site_verification: Mapped[str] = mapped_column(String(100), server_default=text("''"))
    version: Mapped[int] = mapped_column(Integer, server_default=text("1"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_by: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))

    __table_args__ = (
        CheckConstraint("id = 1", name="single_row"),
        CheckConstraint("version >= 1", name="version_positive"),
    )


class SeoPageRow(Base):
    __tablename__ = "seo_pages"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    app: Mapped[str] = mapped_column(String(16), server_default=text("'website'"))
    path: Mapped[str] = mapped_column(String(200))
    title: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(String(320), server_default=text("''"))
    keywords: Mapped[list[str]] = mapped_column(JSONB, server_default=text("'[]'"))
    canonical_url: Mapped[str] = mapped_column(String(500), server_default=text("''"))
    og_title: Mapped[str] = mapped_column(String(120), server_default=text("''"))
    og_description: Mapped[str] = mapped_column(String(320), server_default=text("''"))
    og_image_url: Mapped[str] = mapped_column(String(500), server_default=text("''"))
    og_image_alt: Mapped[str] = mapped_column(String(200), server_default=text("''"))
    twitter_card: Mapped[str] = mapped_column(String(24))
    twitter_title: Mapped[str] = mapped_column(String(120), server_default=text("''"))
    twitter_description: Mapped[str] = mapped_column(String(320), server_default=text("''"))
    index: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    follow: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    in_sitemap: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    change_frequency: Mapped[str] = mapped_column(String(8))
    priority_tenths: Mapped[int] = mapped_column(SmallInteger)
    faq: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default=text("'[]'"))
    version: Mapped[int] = mapped_column(Integer, server_default=text("1"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_by: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))

    __table_args__ = (
        CheckConstraint(
            "path ~ '^/([a-z0-9]+(-[a-z0-9]+)*(/[a-z0-9]+(-[a-z0-9]+)*)*)?$'", name="path_shape"
        ),
        UniqueConstraint("app", "path", name="uq_seo_pages_app_path"),
        CheckConstraint("app IN ('website', 'school_app')", name="app_known"),
        CheckConstraint(
            "twitter_card IN ('summary', 'summary_large_image')", name="twitter_card_known"
        ),
        CheckConstraint(
            "change_frequency IN ('always', 'hourly', 'daily', 'weekly', 'monthly', 'yearly',"
            " 'never')",
            name="change_frequency_known",
        ),
        CheckConstraint("priority_tenths BETWEEN 0 AND 10", name="priority_range"),
        CheckConstraint("NOT in_sitemap OR index", name="sitemap_needs_index"),
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint("jsonb_typeof(faq) = 'array'", name="faq_is_array"),
    )
