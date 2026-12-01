"""legacy id map

Which record in a school's old database became which record here, tenant-scoped under RLS.
The import from the old system reads it to skip what it already brought over, so a run can be
repeated (after a fix in the old data, or to pick up late changes before cutover) without
making duplicates. Rows are only ever added; the app may not change or delete them.

Revision ID: 0032
Revises: 0031
Create Date: 2026-11-30 10:33:39.947295+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

GRANTS = {"legacy_id_map": "SELECT, INSERT"}

revision: str = "0032"
down_revision: str | None = "0031"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "legacy_id_map",
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.String(length=24), nullable=False),
        sa.Column("legacy_id", sa.String(length=64), nullable=False),
        sa.Column("new_id", sa.UUID(), nullable=False),
        sa.Column("imported_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_legacy_id_map_tenant_id_tenants"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("tenant_id", "kind", "legacy_id", name=op.f("pk_legacy_id_map")),
    )
    for table in GRANTS:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"""
            CREATE POLICY tenant_isolation ON {table}
            USING (tenant_id = masms_current_tenant() OR masms_rls_bypass())
            WITH CHECK (tenant_id = masms_current_tenant() OR masms_rls_bypass())
            """
        )
    statements = []
    for table, grants in GRANTS.items():
        statements.append(f"EXECUTE 'REVOKE ALL ON {table} FROM masms_app';")
        statements.append(f"EXECUTE 'GRANT {grants} ON {table} TO masms_app';")
    body = "\n          ".join(statements)
    op.execute(
        f"""
        DO $$
        BEGIN
          IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'masms_app') THEN
          {body}
          END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    for table in GRANTS:
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {table}")
    op.drop_table("legacy_id_map")
