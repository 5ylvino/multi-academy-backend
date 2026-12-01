"""results settings, conduct and skills ratings, historical results

- ``assessment_settings``: one row per school with its results rules (cumulative grading,
  whether positions print, the promotion pass mark). No row means the defaults.
- ``assessment_traits``: the affective and psychomotor traits a school rates, by code. Retired,
  never deleted.
- ``assessment_ratings``: a class teacher's 1-5 rating of a student on a trait for a term.
- ``assessment_historical_results``: results from before the student's time here, entered from
  another document. Voided with a reason, never deleted.

All RLS. The app may delete ratings only (a cleared rating).

Revision ID: 0035
Revises: 0034
Create Date: 2026-11-30 20:00:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0035"
down_revision: str | None = "0034"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

GRANTS = {
    "assessment_settings": "SELECT, INSERT, UPDATE",
    "assessment_traits": "SELECT, INSERT, UPDATE",
    "assessment_ratings": "SELECT, INSERT, UPDATE, DELETE",
    "assessment_historical_results": "SELECT, INSERT, UPDATE",
}


def _user_fk(table: str, name: str, ondelete: str) -> sa.ForeignKeyConstraint:
    column = "student_id" if name == "student" else name
    return sa.ForeignKeyConstraint(
        ["tenant_id", column],
        ["school_users.tenant_id", "school_users.id"],
        name=f"fk_{table}_{name}",
        ondelete=ondelete,
    )


def upgrade() -> None:
    uuid = postgresql.UUID(as_uuid=True)
    stamp = sa.DateTime(timezone=True)
    op.create_table(
        "assessment_settings",
        sa.Column("tenant_id", uuid, nullable=False),
        sa.Column("cumulative", sa.Boolean(), nullable=False),
        sa.Column("class_positions", sa.Boolean(), nullable=False),
        sa.Column("subject_positions", sa.Boolean(), nullable=False),
        sa.Column("pass_mark", sa.Numeric(5, 2), nullable=False),
        sa.Column("updated_at", stamp, nullable=False),
        sa.CheckConstraint("pass_mark BETWEEN 0 AND 100", name="pass_mark_range"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("tenant_id"),
    )
    op.create_table(
        "assessment_traits",
        sa.Column("tenant_id", uuid, nullable=False),
        sa.Column("code", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=60), nullable=False),
        sa.Column("domain", sa.String(length=16), nullable=False),
        sa.Column("ordinal", sa.SmallInteger(), nullable=False),
        sa.Column("active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.CheckConstraint("domain IN ('affective', 'psychomotor')", name="domain_known"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("tenant_id", "code"),
    )
    op.create_table(
        "assessment_ratings",
        sa.Column("tenant_id", uuid, nullable=False),
        sa.Column("term_id", uuid, nullable=False),
        sa.Column("student_id", uuid, nullable=False),
        sa.Column("trait_code", sa.String(length=32), nullable=False),
        sa.Column("rating", sa.SmallInteger(), nullable=False),
        sa.Column("rated_by", uuid, nullable=False),
        sa.Column("rated_at", stamp, nullable=False),
        sa.CheckConstraint("rating BETWEEN 1 AND 5", name="rating_range"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "term_id"],
            ["academic_terms.tenant_id", "academic_terms.id"],
            name="fk_assessment_ratings_term",
            ondelete="CASCADE",
        ),
        _user_fk("assessment_ratings", "student", "CASCADE"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "trait_code"],
            ["assessment_traits.tenant_id", "assessment_traits.code"],
            name="fk_assessment_ratings_trait",
            ondelete="RESTRICT",
        ),
        _user_fk("assessment_ratings", "rated_by", "RESTRICT"),
        sa.PrimaryKeyConstraint("tenant_id", "term_id", "student_id", "trait_code"),
    )
    op.create_table(
        "assessment_historical_results",
        sa.Column("tenant_id", uuid, nullable=False),
        sa.Column("id", uuid, nullable=False),
        sa.Column("student_id", uuid, nullable=False),
        sa.Column("school_name", sa.String(length=160), nullable=False),
        sa.Column("session_label", sa.String(length=40), nullable=False),
        sa.Column("term_label", sa.String(length=40), nullable=False),
        sa.Column("level_label", sa.String(length=60), nullable=False),
        sa.Column("subjects", postgresql.JSONB(), nullable=False),
        sa.Column("average", sa.Numeric(5, 2)),
        sa.Column("note", sa.String(length=500), nullable=False),
        sa.Column("recorded_by", uuid, nullable=False),
        sa.Column("recorded_at", stamp, nullable=False),
        sa.Column("voided_at", stamp),
        sa.Column("voided_by", uuid),
        sa.Column("void_reason", sa.String(length=500)),
        sa.CheckConstraint("average IS NULL OR average BETWEEN 0 AND 100", name="average_range"),
        sa.CheckConstraint("(voided_at IS NULL) = (voided_by IS NULL)", name="void_complete"),
        _user_fk("assessment_historical_results", "student", "CASCADE"),
        _user_fk("assessment_historical_results", "recorded_by", "RESTRICT"),
        _user_fk("assessment_historical_results", "voided_by", "RESTRICT"),
        sa.PrimaryKeyConstraint("tenant_id", "id"),
    )
    op.create_index(
        "ix_assessment_historical_results_student",
        "assessment_historical_results",
        ["tenant_id", "student_id"],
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
    for table in GRANTS:
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {table}")
    op.drop_index(
        "ix_assessment_historical_results_student", table_name="assessment_historical_results"
    )
    op.drop_table("assessment_historical_results")
    op.drop_table("assessment_ratings")
    op.drop_table("assessment_traits")
    op.drop_table("assessment_settings")
