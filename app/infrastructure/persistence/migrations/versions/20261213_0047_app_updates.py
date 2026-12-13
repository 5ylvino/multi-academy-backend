"""over-the-air updates for the mobile app

- ``app_updates``: each published update or rollback, per runtime version and platform, with the
  manifest (or directive) exactly as signed on the publisher's machine and its signature. The
  newest row wins. Platform-level (same for every school), read by anyone: phones ask before
  anyone signs in.
- ``app_update_assets``: the bundles and images, named by their SHA-256; the bytes are in object
  storage under ``app-updates/<hash>``.

The app role may read and add rows, never change or delete them: what was served stays on
record.

Revision ID: 0047
Revises: 0046
Create Date: 2026-12-13 10:00:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0047"
down_revision: str | None = "0046"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "app_updates",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("runtime_version", sa.String(length=64), nullable=False),
        sa.Column("platform", sa.String(length=8), nullable=False),
        sa.Column("kind", sa.String(length=8), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("signature", sa.Text(), nullable=False),
        sa.Column("message", sa.String(length=300), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "platform IN ('ios', 'android')", name=op.f("ck_app_updates_platform_known")
        ),
        sa.CheckConstraint(
            "kind IN ('update', 'rollback')", name=op.f("ck_app_updates_kind_known")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_app_updates")),
    )
    op.create_index(
        "ix_app_updates_latest", "app_updates", ["runtime_version", "platform", "created_at"]
    )
    op.create_table(
        "app_update_assets",
        sa.Column("hash", sa.String(length=64), nullable=False),
        sa.Column("content_type", sa.String(length=100), nullable=False),
        sa.Column("size", sa.BigInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("size >= 0", name=op.f("ck_app_update_assets_size_positive")),
        sa.PrimaryKeyConstraint("hash", name=op.f("pk_app_update_assets")),
    )
    op.execute(
        """
        DO $$
        BEGIN
          IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'masms_app') THEN
            EXECUTE 'REVOKE ALL ON app_updates, app_update_assets FROM masms_app';
            EXECUTE 'GRANT SELECT, INSERT ON app_updates, app_update_assets TO masms_app';
          END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    op.drop_table("app_update_assets")
    op.drop_index("ix_app_updates_latest", table_name="app_updates")
    op.drop_table("app_updates")
