"""register sessions and register settings

- ``attendance_student_marks.period``: ``morning`` or ``afternoon``. Existing marks are morning.
  The one-mark-per-day unique key becomes one mark per student, day and period.
- ``attendance_register_settings``: per school, registers per day (1 or 2), same-day absence
  alerts to guardians, the run of absences that alerts the class teacher, and the
  low-attendance percentage. No row means the defaults. RLS.

Revision ID: 0036
Revises: 0035
Create Date: 2026-11-30 21:00:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0036"
down_revision: str | None = "0035"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "attendance_register_settings"


def upgrade() -> None:
    op.add_column(
        "attendance_student_marks",
        sa.Column(
            "period", sa.String(length=10), server_default=sa.text("'morning'"), nullable=False
        ),
    )
    op.create_check_constraint(
        "period_known", "attendance_student_marks", "period IN ('morning', 'afternoon')"
    )
    op.drop_constraint(
        "uq_attendance_student_marks_student_day", "attendance_student_marks", type_="unique"
    )
    op.create_unique_constraint(
        "uq_attendance_student_marks_student_day_period",
        "attendance_student_marks",
        ["tenant_id", "student_id", "day", "period"],
    )
    op.create_table(
        TABLE,
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("registers_per_day", sa.SmallInteger(), nullable=False),
        sa.Column("absence_alerts", sa.Boolean(), nullable=False),
        sa.Column("alert_after_absences", sa.SmallInteger(), nullable=False),
        sa.Column("low_attendance_percent", sa.SmallInteger(), nullable=False),
        sa.CheckConstraint("registers_per_day IN (1, 2)", name="registers_per_day_range"),
        sa.CheckConstraint("alert_after_absences BETWEEN 0 AND 30", name="alert_after_range"),
        sa.CheckConstraint("low_attendance_percent BETWEEN 50 AND 100", name="low_percent_range"),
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


def downgrade() -> None:
    op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {TABLE}")
    op.drop_table(TABLE)
    # Afternoon marks have no place in a one-mark-per-day register.
    op.execute("DELETE FROM attendance_student_marks WHERE period = 'afternoon'")
    op.drop_constraint(
        "uq_attendance_student_marks_student_day_period",
        "attendance_student_marks",
        type_="unique",
    )
    op.create_unique_constraint(
        "uq_attendance_student_marks_student_day",
        "attendance_student_marks",
        ["tenant_id", "student_id", "day"],
    )
    op.drop_constraint(op.f("ck_attendance_student_marks_period_known"), "attendance_student_marks")
    op.drop_column("attendance_student_marks", "period")
