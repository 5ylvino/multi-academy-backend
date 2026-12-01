"""instalment plans, family discounts and balance forward

- ``finance_invoices.instalments``: the invoice's payment schedule (JSON list of due date and
  amount); empty means everything is due on ``due_on``.
- ``finance_instalment_plans``: a school's ways of splitting a term invoice (share and days after
  the term starts for each part). Retired, never deleted. RLS.
- ``finance_discount_rules``: second-child, third-child and staff-child percentages (basis
  points, at most 50%). RLS.
- Names that came from the old system go: invoice kind ``opening`` becomes ``balance_forward``,
  payment method ``opening_balance`` becomes ``credit_forward``, the ledger account
  ``opening_balances`` becomes ``balances_forward`` and the importer's id map kind follows.

Revision ID: 0037
Revises: 0036
Create Date: 2026-11-30 22:00:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0037"
down_revision: str | None = "0036"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

GRANTS = {
    "finance_instalment_plans": "SELECT, INSERT, UPDATE",
    "finance_discount_rules": "SELECT, INSERT, UPDATE",
}

RENAMES = (
    ("finance_invoices", "kind", "opening", "balance_forward"),
    ("finance_payments", "method", "opening_balance", "credit_forward"),
    ("finance_journal_lines", "account", "opening_balances", "balances_forward"),
    ("legacy_id_map", "kind", "opening_balance", "balance_forward"),
)


def _rename(forward: bool) -> None:
    for table, column, old, new in RENAMES:
        a, b = (old, new) if forward else (new, old)
        op.execute(
            sa.text(f"UPDATE {table} SET {column} = :b WHERE {column} = :a").bindparams(a=a, b=b)
        )


def upgrade() -> None:
    uuid = postgresql.UUID(as_uuid=True)
    op.add_column(
        "finance_invoices",
        sa.Column(
            "instalments", postgresql.JSONB(), server_default=sa.text("'[]'"), nullable=False
        ),
    )
    op.create_table(
        "finance_instalment_plans",
        sa.Column("tenant_id", uuid, nullable=False),
        sa.Column("id", uuid, nullable=False),
        sa.Column("name", sa.String(length=60), nullable=False),
        sa.Column("parts", postgresql.JSONB(), nullable=False),
        sa.Column("active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("tenant_id", "id"),
    )
    op.create_index(
        "uq_finance_instalment_plans_name",
        "finance_instalment_plans",
        ["tenant_id", sa.text("lower(name)")],
        unique=True,
    )
    op.create_table(
        "finance_discount_rules",
        sa.Column("tenant_id", uuid, nullable=False),
        sa.Column("second_child_bp", sa.Integer(), nullable=False),
        sa.Column("third_child_bp", sa.Integer(), nullable=False),
        sa.Column("staff_child_bp", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "second_child_bp BETWEEN 0 AND 5000 AND third_child_bp BETWEEN 0 AND 5000 "
            "AND staff_child_bp BETWEEN 0 AND 5000",
            name="discounts_range",
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("tenant_id"),
    )
    for table, rights in GRANTS.items():
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"""
            CREATE POLICY tenant_isolation ON {table}
            USING (tenant_id = masms_current_tenant() OR masms_rls_bypass())
            WITH CHECK (tenant_id = masms_current_tenant() OR masms_rls_bypass())
            """
        )
        op.execute(
            f"""
            DO $$
            BEGIN
              IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'masms_app') THEN
                EXECUTE 'REVOKE ALL ON {table} FROM masms_app';
                EXECUTE 'GRANT {rights} ON {table} TO masms_app';
              END IF;
            END
            $$;
            """
        )
    _rename(forward=True)


def downgrade() -> None:
    _rename(forward=False)
    for table in GRANTS:
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {table}")
    op.drop_table("finance_discount_rules")
    op.drop_index("uq_finance_instalment_plans_name", table_name="finance_instalment_plans")
    op.drop_table("finance_instalment_plans")
    op.drop_column("finance_invoices", "instalments")
