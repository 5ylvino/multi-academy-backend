"""subject combinations, electives and meeting links

- ``academic_subjects.elective``: an elective is taken only by students who choose it.
- ``academic_combinations``: named sets of subject codes (Science, Arts, Commercial). Codes, not
  ids, so one combination serves every senior level. Retired, never deleted.
- ``academic_student_combinations`` and ``academic_subject_choices``: the combination a student
  follows and the electives they take, per session. Replaced as a whole when set.
- ``timetable_periods.parallel``: elective periods of one class may run at the same time (an
  elective block). The class overlap exclusion now covers only non-parallel periods; the app
  stops a parallel period overlapping a core one. Teacher clashes stay excluded for all periods.
- ``timetable_periods.meeting_url``: an https link to a known meeting service.

Revision ID: 0034
Revises: 0033
Create Date: 2026-11-30 18:00:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0034"
down_revision: str | None = "0033"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: New tables and what the app role may do with them.
GRANTS = {
    "academic_combinations": "SELECT, INSERT, UPDATE",
    "academic_student_combinations": "SELECT, INSERT, DELETE",
    "academic_subject_choices": "SELECT, INSERT, DELETE",
}


def _session_student_fks(table: str) -> list[sa.ForeignKeyConstraint]:
    return [
        sa.ForeignKeyConstraint(
            ["tenant_id", "session_id"],
            ["academic_sessions.tenant_id", "academic_sessions.id"],
            name=f"fk_{table}_session",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "student_id"],
            ["school_users.tenant_id", "school_users.id"],
            name=f"fk_{table}_student",
            ondelete="CASCADE",
        ),
    ]


def upgrade() -> None:
    uuid = postgresql.UUID(as_uuid=True)
    op.add_column(
        "academic_subjects",
        sa.Column("elective", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.create_table(
        "academic_combinations",
        sa.Column("tenant_id", uuid, nullable=False),
        sa.Column("id", uuid, nullable=False),
        sa.Column("name", sa.String(length=60), nullable=False),
        sa.Column(
            "description", sa.String(length=500), server_default=sa.text("''"), nullable=False
        ),
        sa.Column("subject_codes", postgresql.ARRAY(sa.String(length=32)), nullable=False),
        sa.Column("active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "cardinality(subject_codes) BETWEEN 1 AND 15", name="subject_codes_count"
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("tenant_id", "id"),
    )
    op.create_index(
        "uq_academic_combinations_name",
        "academic_combinations",
        ["tenant_id", sa.text("lower(name)")],
        unique=True,
    )
    op.create_table(
        "academic_student_combinations",
        sa.Column("tenant_id", uuid, nullable=False),
        sa.Column("session_id", uuid, nullable=False),
        sa.Column("student_id", uuid, nullable=False),
        sa.Column("combination_id", uuid, nullable=False),
        *_session_student_fks("academic_student_combinations"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "combination_id"],
            ["academic_combinations.tenant_id", "academic_combinations.id"],
            name="fk_academic_student_combinations_combination",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("tenant_id", "session_id", "student_id"),
    )
    op.create_table(
        "academic_subject_choices",
        sa.Column("tenant_id", uuid, nullable=False),
        sa.Column("session_id", uuid, nullable=False),
        sa.Column("student_id", uuid, nullable=False),
        sa.Column("subject_id", uuid, nullable=False),
        *_session_student_fks("academic_subject_choices"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "subject_id"],
            ["academic_subjects.tenant_id", "academic_subjects.id"],
            name="fk_academic_subject_choices_subject",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("tenant_id", "session_id", "student_id", "subject_id"),
    )
    op.create_index(
        "ix_academic_subject_choices_subject",
        "academic_subject_choices",
        ["tenant_id", "session_id", "subject_id"],
    )

    op.add_column(
        "timetable_periods",
        sa.Column("parallel", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.add_column("timetable_periods", sa.Column("meeting_url", sa.String(length=500)))
    op.create_check_constraint(
        "parallel_needs_subject",
        "timetable_periods",
        "NOT parallel OR subject_id IS NOT NULL",
    )
    op.create_check_constraint(
        "meeting_url_https",
        "timetable_periods",
        "meeting_url IS NULL OR meeting_url LIKE 'https://%'",
    )
    op.execute("ALTER TABLE timetable_periods DROP CONSTRAINT ex_timetable_periods_class_overlap")
    op.execute(
        """
        ALTER TABLE timetable_periods ADD CONSTRAINT ex_timetable_periods_class_overlap
        EXCLUDE USING gist (
          tenant_id WITH =, term_id WITH =, class_id WITH =, day WITH =,
          int4range(start_minute, end_minute) WITH &&
        ) WHERE (NOT parallel)
        """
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


def downgrade() -> None:
    # Parallel periods would break the stricter constraint; drop them first.
    op.execute("DELETE FROM timetable_periods WHERE parallel")
    op.execute("ALTER TABLE timetable_periods DROP CONSTRAINT ex_timetable_periods_class_overlap")
    op.execute(
        """
        ALTER TABLE timetable_periods ADD CONSTRAINT ex_timetable_periods_class_overlap
        EXCLUDE USING gist (
          tenant_id WITH =, term_id WITH =, class_id WITH =, day WITH =,
          int4range(start_minute, end_minute) WITH &&
        )
        """
    )
    op.drop_constraint(op.f("ck_timetable_periods_meeting_url_https"), "timetable_periods")
    op.drop_constraint(op.f("ck_timetable_periods_parallel_needs_subject"), "timetable_periods")
    op.drop_column("timetable_periods", "meeting_url")
    op.drop_column("timetable_periods", "parallel")
    for table in reversed(GRANTS):
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {table}")
    op.drop_index("ix_academic_subject_choices_subject", table_name="academic_subject_choices")
    op.drop_table("academic_subject_choices")
    op.drop_table("academic_student_combinations")
    op.drop_index("uq_academic_combinations_name", table_name="academic_combinations")
    op.drop_table("academic_combinations")
    op.drop_column("academic_subjects", "elective")
