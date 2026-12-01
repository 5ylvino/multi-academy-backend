"""seo

Search and social metadata for the public website, edited in the owner console: one site
settings row (names, default description and keywords, social image, organisation, robots rules,
verification tokens, an indexing switch) and one row per public page (title, description,
keywords, canonical address, Open Graph and X cards, indexing, sitemap hints and FAQ).

Both tables belong to the platform, not to a school. Everything in them is printed into public
HTML, so row security lets anyone read them, but only platform scope (the owner console) can
change them. Seeded with what the landing page shipped with on 1 Dec 2026.

Revision ID: 0043
Revises: 0042
Create Date: 2026-12-01 13:00:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0043"
down_revision: str | None = "0042"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SITE = "seo_site_settings"
PAGES = "seo_pages"

_NAME = "MA-SMS — Multi-Academy School Management System"
_DESCRIPTION = (
    "School management software built for Nigerian schools. Report cards, CBT, attendance "
    "alerts to parents, fees with online payment, WAEC and NECO entries, timetables and "
    "payroll, from Creche to SS3."
)
_KEYWORDS = [
    "school management system",
    "school app",
    "school management app",
    "school app Nigeria",
    "school management software Nigeria",
    "school portal Nigeria",
    "report card software",
    "CBT software for schools",
    "school fees payment",
    "WAEC NECO registration",
    "MA-SMS",
    "student information system",
    "school attendance",
    "fee management",
    "academic results",
    "school admin software",
    "Nigeria school management",
]
_ORGANIZATION = {
    "name": "MA-SMS",
    "legal_name": "",
    "logo_url": "/ma-sms-logo.png",
    "email": "",
    "phone": "",
    "same_as": [],
}
_ROBOTS = [{"user_agent": "*", "allow": ["/"], "disallow": ["/api/", "/login", "/register"]}]
#: A fixed id so the seed is the same on every database.
_HOME_ID = "0193a8c0-0000-7000-8000-000000000001"
_REGISTER_DESCRIPTION = (
    "Register your school on MA-SMS and start a free trial. Set up Creche to SS3, report cards, "
    "CBT, attendance alerts to parents and fees in naira in minutes."
)
_SIGN_IN_DESCRIPTION = (
    "Sign in to your school's MA-SMS portal: staff, parents and students in one place for "
    "results, attendance, fees, CBT and messages."
)
#: (id, app, path, title, description, change frequency, priority in tenths). The school app's
#: signed-out pages are the only ones of it search engines may find.
_PAGES = [
    (_HOME_ID, "website", "/", _NAME, _DESCRIPTION, "weekly", 10),
    (
        "0193a8c0-0000-7000-8000-000000000002",
        "school_app",
        "/register",
        "Register your school — free trial | MA-SMS",
        _REGISTER_DESCRIPTION,
        "monthly",
        9,
    ),
    (
        "0193a8c0-0000-7000-8000-000000000003",
        "school_app",
        "/sign-in",
        "Sign in to your school | MA-SMS",
        _SIGN_IN_DESCRIPTION,
        "yearly",
        6,
    ),
]


def _grant(table: str) -> str:
    return f"""
        DO $$
        BEGIN
          IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'masms_app') THEN
            EXECUTE 'GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO masms_app';
            EXECUTE 'REVOKE TRUNCATE ON {table} FROM masms_app';
          END IF;
        END
        $$;
    """


def _policies(table: str) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY {table}_read ON {table} FOR SELECT USING (true)")
    op.execute(
        f"""
        CREATE POLICY {table}_platform ON {table}
        USING (masms_rls_bypass())
        WITH CHECK (masms_rls_bypass())
        """
    )


def upgrade() -> None:
    uuid = postgresql.UUID(as_uuid=True)
    jsonb = postgresql.JSONB()
    empty = sa.text("''")
    op.create_table(
        SITE,
        sa.Column("id", sa.SmallInteger(), nullable=False),
        sa.Column("site_name", sa.String(length=120), nullable=False),
        sa.Column("short_name", sa.String(length=40), nullable=False),
        sa.Column("tagline", sa.String(length=160), server_default=empty, nullable=False),
        sa.Column("default_description", sa.String(length=320), nullable=False),
        sa.Column("default_keywords", jsonb, server_default=sa.text("'[]'"), nullable=False),
        sa.Column("locale", sa.String(length=5), server_default=sa.text("'en_NG'"), nullable=False),
        sa.Column("twitter_site", sa.String(length=16), server_default=empty, nullable=False),
        sa.Column(
            "default_og_image_url", sa.String(length=500), server_default=empty, nullable=False
        ),
        sa.Column(
            "default_og_image_alt", sa.String(length=200), server_default=empty, nullable=False
        ),
        sa.Column("organization", jsonb, nullable=False),
        sa.Column("application_category", sa.String(length=64), nullable=False),
        sa.Column("operating_system", sa.String(length=60), nullable=False),
        sa.Column("indexing_enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("robots_rules", jsonb, server_default=sa.text("'[]'"), nullable=False),
        sa.Column(
            "google_site_verification", sa.String(length=100), server_default=empty, nullable=False
        ),
        sa.Column(
            "bing_site_verification", sa.String(length=100), server_default=empty, nullable=False
        ),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_by", uuid, nullable=True),
        sa.CheckConstraint("id = 1", name=op.f("ck_seo_site_settings_single_row")),
        sa.CheckConstraint("version >= 1", name=op.f("ck_seo_site_settings_version_positive")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_seo_site_settings")),
    )
    op.create_table(
        PAGES,
        sa.Column("id", uuid, nullable=False),
        sa.Column("app", sa.String(length=16), server_default=sa.text("'website'"), nullable=False),
        sa.Column("path", sa.String(length=200), nullable=False),
        sa.Column("title", sa.String(length=120), nullable=False),
        sa.Column("description", sa.String(length=320), server_default=empty, nullable=False),
        sa.Column("keywords", jsonb, server_default=sa.text("'[]'"), nullable=False),
        sa.Column("canonical_url", sa.String(length=500), server_default=empty, nullable=False),
        sa.Column("og_title", sa.String(length=120), server_default=empty, nullable=False),
        sa.Column("og_description", sa.String(length=320), server_default=empty, nullable=False),
        sa.Column("og_image_url", sa.String(length=500), server_default=empty, nullable=False),
        sa.Column("og_image_alt", sa.String(length=200), server_default=empty, nullable=False),
        sa.Column("twitter_card", sa.String(length=24), nullable=False),
        sa.Column("twitter_title", sa.String(length=120), server_default=empty, nullable=False),
        sa.Column(
            "twitter_description", sa.String(length=320), server_default=empty, nullable=False
        ),
        sa.Column("index", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("follow", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("in_sitemap", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("change_frequency", sa.String(length=8), nullable=False),
        sa.Column("priority_tenths", sa.SmallInteger(), nullable=False),
        sa.Column("faq", jsonb, server_default=sa.text("'[]'"), nullable=False),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_by", uuid, nullable=True),
        sa.CheckConstraint(
            "path ~ '^/([a-z0-9]+(-[a-z0-9]+)*(/[a-z0-9]+(-[a-z0-9]+)*)*)?$'",
            name=op.f("ck_seo_pages_path_shape"),
        ),
        sa.CheckConstraint(
            "twitter_card IN ('summary', 'summary_large_image')",
            name=op.f("ck_seo_pages_twitter_card_known"),
        ),
        sa.CheckConstraint(
            "change_frequency IN ('always', 'hourly', 'daily', 'weekly', 'monthly', 'yearly', 'never')",
            name=op.f("ck_seo_pages_change_frequency_known"),
        ),
        sa.CheckConstraint(
            "priority_tenths BETWEEN 0 AND 10", name=op.f("ck_seo_pages_priority_range")
        ),
        sa.CheckConstraint(
            "NOT in_sitemap OR index", name=op.f("ck_seo_pages_sitemap_needs_index")
        ),
        sa.CheckConstraint("version >= 1", name=op.f("ck_seo_pages_version_positive")),
        sa.CheckConstraint("jsonb_typeof(faq) = 'array'", name=op.f("ck_seo_pages_faq_is_array")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_seo_pages")),
        sa.CheckConstraint("app IN ('website', 'school_app')", name=op.f("ck_seo_pages_app_known")),
        sa.UniqueConstraint("app", "path", name=op.f("uq_seo_pages_app_path")),
    )
    for table in (SITE, PAGES):
        _policies(table)
        op.execute(_grant(table))

    site = sa.table(
        SITE,
        sa.column("id", sa.SmallInteger()),
        sa.column("site_name", sa.String()),
        sa.column("short_name", sa.String()),
        sa.column("tagline", sa.String()),
        sa.column("default_description", sa.String()),
        sa.column("default_keywords", jsonb),
        sa.column("default_og_image_alt", sa.String()),
        sa.column("organization", jsonb),
        sa.column("application_category", sa.String()),
        sa.column("operating_system", sa.String()),
        sa.column("robots_rules", jsonb),
        sa.column("updated_at", sa.DateTime(timezone=True)),
    )
    op.execute(
        site.insert().values(
            id=1,
            site_name=_NAME,
            short_name="MA-SMS",
            tagline="The school management system built for Nigerian schools.",
            default_description=_DESCRIPTION,
            default_keywords=_KEYWORDS,
            default_og_image_alt=_NAME,
            organization=_ORGANIZATION,
            application_category="EducationalApplication",
            operating_system="Web",
            robots_rules=_ROBOTS,
            updated_at=sa.func.now(),
        )
    )
    insert_page = sa.text(
        f"""
        INSERT INTO {PAGES} (id, app, path, title, description, twitter_card, change_frequency,
                             priority_tenths, created_at, updated_at)
        VALUES (CAST(:id AS uuid), :app, :path, :title, :description, 'summary_large_image',
                :frequency, :priority, now(), now())
        """
    )
    for page_id, app, path, title, description, frequency, priority in _PAGES:
        op.execute(
            insert_page.bindparams(
                id=page_id,
                app=app,
                path=path,
                title=title,
                description=description,
                frequency=frequency,
                priority=priority,
            )
        )


def downgrade() -> None:
    for table in (PAGES, SITE):
        op.execute(f"DROP POLICY IF EXISTS {table}_platform ON {table}")
        op.execute(f"DROP POLICY IF EXISTS {table}_read ON {table}")
        op.drop_table(table)
