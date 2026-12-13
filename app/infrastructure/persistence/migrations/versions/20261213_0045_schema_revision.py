"""schema revision readable by the API

The runtime roles can't read ``alembic_version`` (revoked in 0001), so the API had no way to tell
that the database was behind its code: an unapplied migration surfaced as a generic 500 on
whichever page first touched it. ``schema_revision()`` returns the applied revision and nothing
else, so readiness can report "schema behind" and startup can log it.

Revision ID: 0045
Revises: 0044
Create Date: 2026-12-13 08:00:00+00:00
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0045"
down_revision: str | None = "0044"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "masms_app"


def upgrade() -> None:
    op.execute(
        """
        CREATE FUNCTION schema_revision() RETURNS text
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public
        AS $$ SELECT version_num FROM alembic_version LIMIT 1 $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION schema_revision() FROM PUBLIC")
    op.execute(
        f"""
        DO $$
        BEGIN
          IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{APP_ROLE}') THEN
            EXECUTE 'GRANT EXECUTE ON FUNCTION schema_revision() TO {APP_ROLE}';
          END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS schema_revision()")
