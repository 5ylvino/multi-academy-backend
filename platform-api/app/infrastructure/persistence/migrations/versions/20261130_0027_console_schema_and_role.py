"""console schema and role

Owner-console data moves out of reach of the school-facing database role:

- ``platform_users`` and ``platform_mfa_factors`` move to a ``console`` schema. The app role
  (``masms_app``) has no access to it; the console role (``masms_console``) does.
- ``masms_console`` is a member of ``masms_app`` (granted where the roles are created, not here),
  so it may do everything the app role may, and platform-wide work (the owner console, billing,
  sweeps across schools) runs on it.
- ``masms_rls_bypass()`` now needs the console role as well as the ``app.rls_bypass`` setting.
  A connection as ``masms_app`` can't lift tenant isolation even if something sets that setting.
  The database owner (migrations) and superusers keep it.
- School screens see console staff only through ``platform_staff_names`` (id and name), for the
  audit trail.

``masms_console`` is created outside migrations, like ``masms_app``:
``CREATE ROLE masms_console LOGIN NOSUPERUSER NOBYPASSRLS; GRANT masms_app TO masms_console;``
The object grants below apply once it exists.

Revision ID: 0027
Revises: 0026
Create Date: 2026-11-30 09:10:00.000000+00:00
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0027"
down_revision: str | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CONSOLE_TABLES = ("platform_users", "platform_mfa_factors")

_BYPASS_HARDENED = """
CREATE OR REPLACE FUNCTION masms_rls_bypass() RETURNS boolean
LANGUAGE sql STABLE PARALLEL SAFE AS
$$
  SELECT coalesce(current_setting('app.rls_bypass', true), '') = 'on'
    AND (
      EXISTS (
        SELECT 1 FROM pg_roles r
        WHERE r.rolname = 'masms_console' AND pg_has_role(current_user, r.oid, 'USAGE')
      )
      OR current_user = (
        SELECT pg_get_userbyid(d.datdba) FROM pg_database d WHERE d.datname = current_database()
      )
      OR coalesce((SELECT r.rolsuper FROM pg_roles r WHERE r.rolname = current_user), false)
    )
$$
"""

_BYPASS_OLD = """
CREATE OR REPLACE FUNCTION masms_rls_bypass() RETURNS boolean
LANGUAGE sql STABLE PARALLEL SAFE AS
$$ SELECT coalesce(current_setting('app.rls_bypass', true), '') = 'on' $$
"""


def upgrade() -> None:
    op.execute("CREATE SCHEMA IF NOT EXISTS console")
    op.execute("REVOKE ALL ON SCHEMA console FROM PUBLIC")
    for table in CONSOLE_TABLES:
        op.execute(f"ALTER TABLE public.{table} SET SCHEMA console")
    op.execute(_BYPASS_HARDENED)
    op.execute(
        """
        CREATE VIEW public.platform_staff_names AS
        SELECT id, full_name FROM console.platform_users
        """
    )
    op.execute(
        """
        DO $$
        BEGIN
          IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'masms_app') THEN
            EXECUTE 'REVOKE ALL ON console.platform_users, console.platform_mfa_factors '
                    'FROM masms_app';
            EXECUTE 'REVOKE ALL ON SCHEMA console FROM masms_app';
            EXECUTE 'GRANT SELECT ON public.platform_staff_names TO masms_app';
          END IF;
          IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'masms_console') THEN
            EXECUTE 'GRANT USAGE ON SCHEMA public, console TO masms_console';
            EXECUTE 'GRANT SELECT, INSERT, UPDATE, DELETE ON console.platform_users, '
                    'console.platform_mfa_factors TO masms_console';
          END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
          IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'masms_console') THEN
            EXECUTE 'REVOKE ALL ON console.platform_users, console.platform_mfa_factors '
                    'FROM masms_console';
            EXECUTE 'REVOKE ALL ON SCHEMA console FROM masms_console';
          END IF;
        END
        $$;
        """
    )
    op.execute("DROP VIEW IF EXISTS public.platform_staff_names")
    op.execute(_BYPASS_OLD)
    for table in CONSOLE_TABLES:
        op.execute(f"ALTER TABLE console.{table} SET SCHEMA public")
    op.execute(
        """
        DO $$
        BEGIN
          IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'masms_app') THEN
            EXECUTE 'GRANT SELECT, INSERT, UPDATE, DELETE ON public.platform_users, '
                    'public.platform_mfa_factors TO masms_app';
          END IF;
        END
        $$;
        """
    )
    op.execute("DROP SCHEMA IF EXISTS console")
