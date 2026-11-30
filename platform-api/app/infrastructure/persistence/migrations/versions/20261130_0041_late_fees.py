"""late fees

- ``finance_late_fee_rules``: a school's late fee (flat amount or a percentage of the overdue
  amount with an optional cap) and grace days. No row means late fees are off. RLS.
- ``finance_invoices.late_fee_for``: a late fee is its own invoice (kind ``late_fee``) naming the
  overdue invoice. A unique index allows one per invoice whatever its status, so a fee waived by
  voiding it is never charged again.

Revision ID: 0041
Revises: 0040
Create Date: 2026-11-30 21:00:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0041"
down_revision: str | None = "0040"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "finance_late_fee_rules"


def upgrade() -> None:
    uuid = postgresql.UUID(as_uuid=True)
    op.create_table(
        TABLE,
        sa.Column("tenant_id", uuid, nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("flat_minor", sa.BigInteger(), nullable=False),
        sa.Column("percent_bp", sa.Integer(), nullable=False),
        sa.Column("grace_days", sa.SmallInteger(), nullable=False),
        sa.Column("cap_minor", sa.BigInteger(), nullable=True),
        sa.Column("set_by", uuid, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("kind IN ('flat', 'percent')", name="kind_known"),
        sa.CheckConstraint(
            "flat_minor >= 0 AND percent_bp BETWEEN 1 AND 2500 AND grace_days BETWEEN 0 AND 90 "
            "AND (cap_minor IS NULL OR cap_minor > 0)",
            name="rules_range",
        ),
        sa.CheckConstraint(
            "NOT enabled OR kind <> 'flat' OR flat_minor > 0", name="flat_has_amount"
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("tenant_id"),
    )
    op.execute(f"ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {TABLE} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"""
        CREATE POLICY tenant_isolation ON {TABLE}
        USING (tenant_id = masms_current_tenant() OR masms_rls_bypass())
        WITH CHECK (tenant_id = masms_current_tenant() OR masms_rls_bypass())
        """
    )
    op.execute(
        f"""
        DO $$
        BEGIN
          IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'masms_app') THEN
            EXECUTE 'REVOKE ALL ON {TABLE} FROM masms_app';
            EXECUTE 'GRANT SELECT, INSERT, UPDATE ON {TABLE} TO masms_app';
          END IF;
        END
        $$;
        """
    )

    op.add_column("finance_invoices", sa.Column("late_fee_for", uuid, nullable=True))
    op.create_foreign_key(
        "fk_finance_invoices_late_fee_for",
        "finance_invoices",
        "finance_invoices",
        ["tenant_id", "late_fee_for"],
        ["tenant_id", "id"],
        ondelete="RESTRICT",
    )
    op.create_check_constraint(
        "late_fee_names_invoice",
        "finance_invoices",
        "(kind = 'late_fee') = (late_fee_for IS NOT NULL)",
    )
    op.create_index(
        "uq_finance_invoices_late_fee",
        "finance_invoices",
        ["tenant_id", "late_fee_for"],
        unique=True,
        postgresql_where=sa.text("late_fee_for IS NOT NULL"),
    )


def downgrade() -> None:
    op.execute("DELETE FROM finance_invoices WHERE kind = 'late_fee'")
    op.drop_index(
        "uq_finance_invoices_late_fee",
        table_name="finance_invoices",
        postgresql_where=sa.text("late_fee_for IS NOT NULL"),
    )
    op.drop_constraint("late_fee_names_invoice", "finance_invoices", type_="check")
    op.drop_constraint("fk_finance_invoices_late_fee_for", "finance_invoices", type_="foreignkey")
    op.drop_column("finance_invoices", "late_fee_for")
    op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {TABLE}")
    op.drop_table(TABLE)
