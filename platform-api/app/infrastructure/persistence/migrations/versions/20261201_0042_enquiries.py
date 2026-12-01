"""enquiries

Demo and contact requests from the public website, replacing the old control server's
``customer_tickets``. The table belongs to the platform, not to a school. Row security lets anyone
add a row (the public form runs without a school or a session) but only platform scope (the owner
console) can read or change one, so no school-facing request can ever see a prospect's details.
References (``REQ-000042``) come from a sequence. The app never deletes enquiries.

Revision ID: 0042
Revises: 0041
Create Date: 2026-12-01 11:00:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0042"
down_revision: str | None = "0041"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "enquiries"


def upgrade() -> None:
    uuid = postgresql.UUID(as_uuid=True)
    op.create_table(
        TABLE,
        sa.Column("id", uuid, nullable=False),
        sa.Column("reference", sa.String(length=16), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("email", sa.String(length=254), nullable=False),
        sa.Column("phone", sa.String(length=32), server_default=sa.text("''"), nullable=False),
        sa.Column("organization", sa.String(length=160), nullable=False),
        sa.Column("message", sa.Text(), server_default=sa.text("''"), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("note", sa.Text(), server_default=sa.text("''"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_by", uuid, nullable=True),
        sa.CheckConstraint("kind IN ('demo', 'contact')", name=op.f("ck_enquiries_kind_known")),
        sa.CheckConstraint(
            "status IN ('new', 'contacted', 'closed')", name=op.f("ck_enquiries_status_known")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_enquiries")),
        sa.UniqueConstraint("reference", name=op.f("uq_enquiries_reference")),
    )
    op.create_index("ix_enquiries_status", TABLE, ["status", "id"])
    op.execute("CREATE SEQUENCE enquiry_number_seq START 1")
    op.execute(f"ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {TABLE} FORCE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY enquiries_submit ON {TABLE} FOR INSERT WITH CHECK (true)")
    op.execute(
        f"""
        CREATE POLICY enquiries_platform ON {TABLE}
        USING (masms_rls_bypass())
        WITH CHECK (masms_rls_bypass())
        """
    )
    op.execute(
        """
        DO $$
        BEGIN
          IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'masms_app') THEN
            EXECUTE 'GRANT SELECT, INSERT, UPDATE ON enquiries TO masms_app';
            EXECUTE 'REVOKE DELETE, TRUNCATE ON enquiries FROM masms_app';
            EXECUTE 'GRANT USAGE ON SEQUENCE enquiry_number_seq TO masms_app';
          END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    op.execute(f"DROP POLICY IF EXISTS enquiries_platform ON {TABLE}")
    op.execute(f"DROP POLICY IF EXISTS enquiries_submit ON {TABLE}")
    op.drop_index("ix_enquiries_status", table_name=TABLE)
    op.drop_table(TABLE)
    op.execute("DROP SEQUENCE IF EXISTS enquiry_number_seq")
