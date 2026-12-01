"""seo: school app only

SEO managed from the console now covers only the school app's public pages (``/register`` and
``/sign-in`` on app.mas.ng); the marketing site keeps the metadata it ships with. This removes
the website's rows, the website-only robots rules and FAQ columns, and limits ``seo_pages.app``
to ``school_app``.

Downgrading restores the columns (empty) and the wider check, but not the website's rows.

Revision ID: 0044
Revises: 0043
Create Date: 2026-12-01 16:30:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0044"
down_revision: str | None = "0043"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SITE = "seo_site_settings"
PAGES = "seo_pages"


def upgrade() -> None:
    op.execute(sa.text("DELETE FROM seo_pages WHERE app <> 'school_app'"))
    op.drop_constraint(op.f("ck_seo_pages_faq_is_array"), PAGES, type_="check")
    op.drop_column(PAGES, "faq")
    op.drop_column(SITE, "robots_rules")
    op.drop_constraint(op.f("ck_seo_pages_app_known"), PAGES, type_="check")
    op.create_check_constraint(op.f("ck_seo_pages_app_known"), PAGES, "app = 'school_app'")
    op.alter_column(PAGES, "app", server_default=sa.text("'school_app'"))


def downgrade() -> None:
    jsonb = postgresql.JSONB(astext_type=sa.Text())
    op.alter_column(PAGES, "app", server_default=sa.text("'website'"))
    op.drop_constraint(op.f("ck_seo_pages_app_known"), PAGES, type_="check")
    op.create_check_constraint(
        op.f("ck_seo_pages_app_known"), PAGES, "app IN ('website', 'school_app')"
    )
    op.add_column(
        SITE,
        sa.Column("robots_rules", jsonb, server_default=sa.text("'[]'"), nullable=False),
    )
    op.add_column(PAGES, sa.Column("faq", jsonb, server_default=sa.text("'[]'"), nullable=False))
    op.create_check_constraint(
        op.f("ck_seo_pages_faq_is_array"), PAGES, "jsonb_typeof(faq) = 'array'"
    )
